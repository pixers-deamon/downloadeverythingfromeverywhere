"""CineCloud gate -> direct file, resolved in a real browser.

A gate page (cinecloud.top/f/<id>) shows a Cloudflare Turnstile widget;
once the browser passes it, the server injects server buttons whose
hrefs are one-shot per-link tokens. Following an FSL/V2 token with the
unlocked session's cookies gives a 307 to the real file.

Browser: patchright, headless Chromium (bundled first; local fallback
to installed Chrome). Import is lazy at call time so the API still runs
when the dependency/browser is absent."""

import json
import re
import threading
import time
from urllib.parse import quote, urljoin

PLACEHOLDER_MARK = "watch online"
PLACEHOLDER_SIZE = 271708
KNOWN_BUCKETS = (
    "https://pub-fe84306351b44b68831c72bcccd14c0b.r2.dev/",
    "https://pub-c3832f3d480f4723954220151db6751a.r2.dev/",
)
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)


_BROWSER_LOCK = threading.Lock()


def _probe_real(url):
    """True when url really serves a file (not the 271 KB placeholder)."""
    from scrapers import _http

    s = _http.session()
    try:
        r = s.get(url, headers={"Range": "bytes=0-0"}, timeout=10, allow_redirects=True)
    except Exception:
        return False
    if r is None or int(getattr(r, "status_code", 0) or 0) not in (200, 206):
        return False
    cr = r.headers.get("content-range") or ""
    total = None
    m = re.search(r"/(\d+)\s*$", cr)
    if m:
        total = int(m.group(1))
    if total is None:
        cl = r.headers.get("content-length")
        try:
            total = int(cl) if cl else None
        except Exception:
            total = None
    if total is None:
        return True
    if PLACEHOLDER_MARK in (url or "").lower():
        return False
    return total != PLACEHOLDER_SIZE


def bucket_guess(filename):
    """Public-bucket direct URL built from the gate's filename, or None."""
    if not filename:
        return None
    enc = quote(filename, safe="()-._~ ").replace(" ", "%20")
    for b in KNOWN_BUCKETS:
        yield b + enc


_browser = None
_browser_pw = None


def _get_browser():
    global _browser, _browser_pw
    if _browser is not None:
        return _browser
    from patchright.sync_api import sync_playwright

    _browser_pw = sync_playwright().start()
    try:
        _browser = _browser_pw.chromium.launch(
            headless=True,
            args=[f"--user-agent={_UA}", "--no-sandbox"],
        )
    except Exception:
        _browser = _browser_pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=[f"--user-agent={_UA}", "--no-sandbox"],
        )
    return _browser


def _resolve_in_browser(gate_url, timeout_s=30.0):
    if not _BROWSER_LOCK.acquire(timeout=max(0.1, timeout_s)):
        return None
    try:
        return _resolve_in_browser_once(gate_url, timeout_s)
    finally:
        _BROWSER_LOCK.release()


def _resolve_in_browser_once(gate_url, timeout_s=30.0):
    """Return a direct file URL, or None (unlocked tokens are per-session)."""
    deadline = time.monotonic() + max(8.0, timeout_s)
    browser = _get_browser()
    ctx = None
    try:
        ctx = browser.new_context(user_agent=_UA)
        page = ctx.new_page()
        buttons = []
        for _attempt in range(3):
            if time.monotonic() > deadline:
                break
            left = deadline - time.monotonic()
            if left <= 1:
                break
            try:
                page.goto(gate_url, wait_until="domcontentloaded", timeout=max(1000, int(left * 1000)))
            except Exception:
                continue
            for _i in range(13):
                time.sleep(1.2)
                if time.monotonic() > deadline:
                    break
                try:
                    count = page.locator("#download-buttons-container a").count()
                except Exception:
                    count = 0
                if count:
                    raw = page.evaluate(
                        "JSON.stringify([...document.querySelectorAll('#download-buttons-container a')].map(a=>({cls:a.className||'', href:a.getAttribute('href')||''})))"
                    )
                    try:
                        buttons = json.loads(raw)
                    except Exception:
                        buttons = []
                    break
                try:
                    note = page.locator("#cf-ts-note").inner_text(timeout=300)
                except Exception:
                    note = ""
                if "failed" in (note or "").lower() or "could not" in (note or "").lower():
                    break
            if buttons:
                break
        if not buttons:
            return None
        ranked = []
        for b in buttons:
            cls = set((b.get("cls") or "").split())
            if "dl-fsl" in cls:
                ranked.append((0, b))
            elif "dl-v2" in cls:
                ranked.append((1, b))
            elif "fsl-btn" in cls:
                ranked.append((2, b))
        ranked.sort(key=lambda x: x[0])
        for _rank, b in ranked:
            href = (b.get("href") or "").strip()
            if not href:
                continue
            if time.monotonic() > deadline:
                break
            tok_url = urljoin(gate_url, href)
            try:
                r = ctx.request.get(tok_url, max_redirects=0, headers={"Referer": gate_url})
                loc = r.headers.get("location") or ""
            except Exception:
                continue
            if not loc:
                continue
            direct = urljoin(tok_url, loc)
            if PLACEHOLDER_MARK in direct.lower():
                continue
            return direct
        return None
    finally:
        try:
            if ctx:
                ctx.close()
        except Exception:
            pass
