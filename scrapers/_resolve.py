"""Follow public download hops toward direct file URLs."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import base64
import codecs
import json
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

GOOGLE = re.compile(r"https://video-downloads\.googleusercontent\.com/[^\s\"'<>]+")
GOFILE = re.compile(r"https://gofile\.io/d/[A-Za-z0-9]+")
FASTD = re.compile(r"https?://fastdl\.zip/embed\?download=[A-Za-z0-9]+")
GOFLIX = re.compile(r"https?://goflix\.[a-z]+/[^\s\"'<>]+")
VIKING_F = re.compile(r"https?://(?:[\w-]+\.)?vikingfile\.com/f/[A-Za-z0-9]+")
KMHD_HOST = re.compile(
    r"(acefile\.|anidrive|topddl|drive\.google|gdflix|filepress|gofile|"
    r"hubdrive|hubcloud|pixeldrain|katdrive)",
    re.I,
)
UNWRAP = re.compile(
    r"nexdrive|gdflix|gdlink|hubcloud|hubdrive|vikingfile\.com/f/|kmhd\.eu|"
    r"fastdl\.zip/embed|greenmotors\.|cinecloud\.top/f/",
    re.I,
)
DEAD_HUB_HOSTS = frozenset({"hubcloud.ink", "hubcloud.co", "hubcloud.cc", "hubcloud.me", "hubcloud.xyz"})
PORTAL_HOST = re.compile(r"(?:^|\.)transfer\.it$", re.I)
HUB_REFERER = "https://4khdhub.one/"
_local = threading.local()


def is_dead_hub_url(url):
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        path = u.path or ""
        if re.match(r"^(?:pixel|gpdl)\.", host):
            return True
        if host.startswith("hubdrive."):
            return True
        if host == "rohitkiskk.workers.dev":
            return True
        if host.startswith("hubcloud.") and (path.startswith("/drive/") or path.startswith("/tg/")):
            return True
        if re.search(r"(?:^|\.)pixeldrain\.(?:dev|com)$", host):
            return True
        if host in DEAD_HUB_HOSTS:
            return True
        return False
    except Exception:
        return True


def _b64(s):
    try:
        t = re.sub(r"\s+", "", str(s or ""))
        t += "=" * (-len(t) % 4)
        return base64.b64decode(t).decode("latin-1")
    except Exception:
        return None


def _rot13(s):
    try:
        return codecs.decode(s, "rot_13")
    except Exception:
        return s


def _decode_gate(encoded):
    x1 = _b64(encoded)
    if not x1:
        return None

    def parse(fn):
        try:
            j = fn()
            return j if isinstance(j, dict) and (j.get("o") or j.get("data")) else None
        except Exception:
            return None

    tries = [
        lambda: json.loads(_b64(_rot13(_b64(x1)))),
        lambda: json.loads(_b64(_b64(x1))),
        lambda: json.loads(_b64(_rot13(x1))),
        lambda: json.loads(_b64(_rot13(_b64(_b64(x1))))),
    ]
    for fn in tries:
        j = parse(fn)
        if j:
            return j
    return None


def _remaining(cap):
    dl = getattr(_local, "deadline", None)
    if dl is None:
        return cap
    left = dl - time.monotonic()
    return left if left < cap else cap


def _get(s, url, timeout=6, **kw):
    t = _remaining(timeout)
    if t <= 0.2:
        return None
    kw["timeout"] = t
    try:
        return s.get(url, **kw)
    except Exception:
        return None


_CC_GATE_RE = re.compile(r"^https://(?:[^/]+\.)?cinecloud\.top/f/[\w-]+", re.I)


def _cinecloud_direct(s, url):
    """Gate link -> real direct file URL, or None.

    Cheap path first: the gate <title> is the filename and some files live
    on known public R2 buckets. Browser unlock (patchright) is the fallback
    and is only attempted when DEFE_CF_BROWSER=1; otherwise the gate link
    is kept as-is.
    """
    low = (url or "").lower()
    if "cinecloud.top" not in low or "/f/" not in low:
        return None
    try:
        from scrapers._cfbrowser import bucket_guess
        from scrapers._cfbrowser import _probe_real

        r = _get(s, url)
        if not r or r.status_code != 200:
            return None
        m = re.search(r"<title>(.*?)</title>", r.text or "", re.S | re.I)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        filename = re.sub(r"^CineCloud\s*\|\s*", "", title).strip()
        for cand in bucket_guess(filename):
            if _probe_real(cand):
                return cand
    except Exception:
        pass
    if os.environ.get("DEFE_CF_BROWSER") == "1":
        rem = _remaining(30.0)
        if rem >= 5.0:
            try:
                from scrapers._cfbrowser import _resolve_in_browser, _probe_real

                direct = _resolve_in_browser(url, timeout_s=rem)
                if direct and _probe_real(direct):
                    return direct
            except Exception:
                pass
    return None


def _probe(s, url):
    """Range GET a final file URL. Keep on network failure; drop 4xx/5xx/HTML."""
    # CineCloud direct file URLs (public R2) are probed normally; the
    # gate pages themselves are HTML by design and must be kept.
    if _CC_GATE_RE.search(url or ""):
        return True
    r = _get(s, url, timeout=5, headers={"Range": "bytes=0-0", "Accept": "*/*"}, allow_redirects=True, stream=True)
    if r is None:
        return True
    try:
        code = int(getattr(r, "status_code", 0) or 0)
        if code == 429:  # rate-limited by host; link may still be fine for the user
            return True
        if code not in (200, 206):
            return False
        ct = str(r.headers.get("content-type") or "").lower()
        return not re.search(r"text/html|application/json|text/xml|application/xml", ct)
    finally:
        try:
            r.close()
        except Exception:
            pass


def _uniq(urls):
    seen, out = set(), []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _nexdrive(s, url):
    r = _get(s, url)
    if not r or r.status_code != 200:
        return []
    m = FASTD.search(r.text)
    if not m:
        return []
    r2 = _get(s, m.group(0))
    if not r2:
        return []
    g = GOOGLE.search(r2.text)
    return [g.group(0)] if g else []


def _gdflix_workers(html, base):
    soup = BeautifulSoup(html or "", "html.parser")
    resume, other = [], []
    for a in soup.find_all("a", href=True):
        href = urljoin(base, (a.get("href") or "").strip())
        host = (urlparse(href).hostname or "").lower()
        if not host.endswith(".workers.dev") or is_dead_hub_url(href):
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).upper()
        if "CLOUD RESUME" in text:
            resume.append(href)
        elif "::" in href:
            other.append(href)
    return _uniq(resume or other)[:1]


def _gdflix_generate(s, page_url, html):
    """POST the page's generate() form, then poll ?xhr=1 until the
    workers.dev link is ready (queued files flip after a few seconds)."""
    mkey = re.search(r"""formData\.append\(\s*["']key["']\s*,\s*["']([^"']+)["']""", html or "")
    if not mkey:
        return []
    mtok = re.search(r"""cf_token\s*=\s*["']([^"']*)["']""", html or "")
    host = urlparse(page_url).hostname or ""
    headers = {"x-token": host, "Referer": page_url}
    try:
        rp = s.post(
            page_url,
            data={
                "action": "cloud",
                "key": mkey.group(1),
                "action_token": mtok.group(1) if mtok else "",
            },
            headers=headers,
            timeout=max(0.3, _remaining(6)),
        )
        if not rp or rp.status_code != 200:
            return []
        data = rp.json()
    except Exception:
        return []
    tok = data.get("url") or data.get("visit_url") or data.get("Quick_url")
    if not tok:
        return []
    tok_url = urljoin(page_url, str(tok).replace("\\/", "/"))
    sep = "&" if "?" in tok_url else "?"
    for _ in range(3):
        try:
            rx = s.get(
                tok_url + sep + "xhr=1",
                headers={**headers, "X-Requested-With": "XMLHttpRequest"},
                timeout=max(0.3, _remaining(6)),
            )
            if not rx or rx.status_code != 200:
                return []
            j = rx.json()
        except Exception:
            return []
        redir = j.get("redirect")
        if redir:
            rr = _get(s, urljoin(page_url, str(redir)), headers={"Referer": tok_url})
            if rr and rr.status_code == 200:
                direct = _gdflix_workers(rr.text or "", rr.url or page_url)
                if direct:
                    return direct
            return []
        if j.get("done") or j.get("status") in ("SUCCEEDED", "SUCCESS", "COMPLETED", "DONE"):
            break
        time.sleep(0.5)
    # Task may have finished server-side; the plain cloud page now has the link.
    rr = _get(s, page_url, headers={"Referer": page_url})
    if rr and rr.status_code == 200:
        return _gdflix_workers(rr.text or "", rr.url or page_url)
    return []


def _jina_get(s, url):
    """Fetch through r.jina.ai when Cloudflare blocks the server's IP."""
    r = _get(
        s,
        "https://r.jina.ai/" + url,
        timeout=8,
        headers={"Accept": "text/plain", "X-Return-Format": "html"},
    )
    return r if r is not None and r.status_code == 200 else None


def _gdflix_cloud_page(s, href, pages, referer):
    r2 = _get(s, href, headers={"Referer": referer})
    proxied = not r2 or r2.status_code != 200
    if proxied:
        r2 = _jina_get(s, href)
    if not r2 or r2.status_code != 200:
        return []
    page_url = href if proxied else (r2.url or href)
    pages.append(page_url)
    html = r2.text or ""
    direct = _gdflix_workers(html, page_url)
    if direct:
        return direct
    if re.search(r"Generate Cloud Link|id=[\"']cloud[\"']|In Queue|Please Wait", html):
        return [] if proxied else _gdflix_generate(s, page_url, html)
    return []


def _gdflix(s, url):
    r = _get(s, url)
    proxied = not r or r.status_code != 200
    if proxied:
        r = _jina_get(s, url)
    if not r or r.status_code != 200:
        return []
    html = r.text or ""
    base = url if proxied else (r.url or url)
    # Already on a /cloud/ page: its CLOUD RESUME anchor is a fresh direct link.
    direct = _gdflix_workers(html, base)
    if direct:
        return direct
    # FAST CLOUD / TERABOX -> /cloud/<id>/<code>. Ready files embed the
    # workers.dev link; queued ones need the generate + ?xhr=1 poll.
    soup = BeautifulSoup(html, "html.parser")
    pages = []
    cloud = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base, (a.get("href") or "").strip())
        if re.search(r"/(?:cloud|cflare)/\d+/[^/\s?#]+", urlparse(href).path or ""):
            if href not in cloud:
                cloud.append(href)
    for href in cloud[:2]:
        direct = _gdflix_cloud_page(s, href, pages, base)
        if direct:
            return direct
    out = GOFILE.findall(html)
    for m in GOFLIX.finditer(html):
        r2 = _get(s, m.group(0))
        if not r2:
            continue
        out.extend(GOFILE.findall(r2.text))
        out.extend(VIKING_F.findall(r2.text))
    return _uniq(out)


def _gate(s, url, referer=None):
    r = _get(s, url, headers={"Referer": referer or HUB_REFERER})
    if not r or r.status_code != 200:
        return None
    html = r.text or ""
    m = (
        re.search(r"s\(\s*'o'\s*,\s*'([^']+)'", html)
        or re.search(r"localStorage\.setItem\(\s*'o'\s*,\s*'([^']+)'", html)
        or re.search(r's\(\s*"o"\s*,\s*"([^"]+)"', html)
    )
    if not m:
        return None
    j = _decode_gate(m.group(1))
    if not j:
        return None
    if j.get("o"):
        final = _b64(str(j["o"]))
        if final and re.match(r"^https?://", final.strip()):
            return final.strip()
    data = str(j.get("data") or "").strip()
    blog = str(j.get("blog_url") or "").strip()
    if data and blog:
        r2 = _get(s, f"{blog}?re={data}", headers={"Referer": HUB_REFERER})
        body = (r2.text or "").strip() if r2 else ""
        if re.match(r"^https?://", body):
            return body
        m2 = re.search(r'var\s+reurl\s*=\s*["\']([^"\']+)["\']', body)
        if m2:
            return m2.group(1)
    return None


def _hubcloud(s, url, referer=None):
    """HubCloud drive page -> gamerxyt mirror page -> final direct file URLs."""
    r = _get(s, url, headers={"Referer": referer or HUB_REFERER})
    if not r or r.status_code != 200:
        return []
    html = r.text or ""
    gen = None
    soup = BeautifulSoup(html, "html.parser")
    el = soup.find(id="download")
    if el and el.get("href"):
        gen = el["href"]
    if not gen:
        m = re.search(r"(?:https?://gamerxyt\.com)?/hubcloud\.php\?[^\s\"'<>]+", html)
        if m:
            gen = m.group(0)
    if gen:
        gen = urljoin("https://gamerxyt.com/", gen.strip())
        r2 = _get(s, gen, headers={"Referer": url})
        if r2 and r2.status_code == 200:
            page = BeautifulSoup(r2.text or "", "html.parser")
            cands, seen = [], set()
            for a in page.find_all("a", href=True):
                href = urljoin("https://gamerxyt.com/", (a.get("href") or "").strip())
                text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
                if not href.startswith("http") or href in seen or is_dead_hub_url(href):
                    continue
                host = (urlparse(href).hostname or "").lower()
                if PORTAL_HOST.search(host):
                    continue
                if text.startswith("Download File"):
                    rank = 0
                elif text.startswith("Download ["):
                    rank = 1
                elif "10Gbps" in text:
                    if not re.search(r"pixel\.|workers\.dev", href):
                        continue
                    rank = 1
                else:
                    continue
                seen.add(href)
                cands.append((rank, href))
                if len(cands) >= 8:
                    break
            if cands:
                cands.sort(key=lambda x: x[0])
                return _uniq([h for _, h in cands])
    mraw = re.search(r"""var\s+url\s*=\s*['"](.*?)['"]""", html) or re.search(
        r"""window\.location(?:\.href)?\s*=\s*['"](.*?)['"]""", html
    )
    if mraw:
        raw = mraw.group(1)
        if re.match(r"^https?://", raw) and "gamerxyt" not in raw and not is_dead_hub_url(raw):
            return [raw]
        return []
    out = []
    for a in soup.find_all("a", href=True):
        href = urljoin(url, (a.get("href") or "").strip())
        text = a.get_text(" ", strip=True)
        if not href.startswith("http") or href in out or is_dead_hub_url(href):
            continue
        host = (urlparse(href).hostname or "").lower()
        if PORTAL_HOST.search(host):
            continue
        if "FSL" in text or "Download File" in text:
            out.append(href)
            if len(out) >= 6:
                break
    return _uniq(out)


def _viking(s, url):
    r = _get(s, url, allow_redirects=True, headers={"Range": "bytes=0-0"}, stream=True)
    if not r:
        return [url]
    try:
        final = r.url or url
    finally:
        try:
            r.close()
        except Exception:
            pass
    return [final] if "/download/" in final else [url]


def _kmhd(s, url):
    r = _get(s, url)
    if not r or r.status_code != 200:
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith("http") and KMHD_HOST.search(href):
            out.append(href)
    return _uniq(out)


def closer(s, url, referer=None):
    """Closer URLs, or [] to drop a sketchy hop, or [url] to keep the portal."""
    low = (url or "").lower()
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if "nexdrive" in low or "fastdl.zip/embed" in low:
        if "fastdl.zip/embed" in low:
            r = _get(s, url)
            g = GOOGLE.search(r.text) if r else None
            return [g.group(0)] if g else []
        return _nexdrive(s, url)
    if "gdflix" in low or "gdlink" in low:
        return _gdflix(s, url)
    if host.startswith("greenmotors."):
        tgt = _gate(s, url, referer)
        if not tgt:
            return []
        try:
            thost = (urlparse(tgt).hostname or "").lower()
        except Exception:
            return []
        if thost.startswith("hubdrive."):
            return []
        if "hubcloud" in thost:
            return _hubcloud(s, tgt, referer)
        if is_dead_hub_url(tgt):
            return []
        return [tgt]
    if host in DEAD_HUB_HOSTS:
        return []
    if "hubcloud" in host:
        return _hubcloud(s, url, referer)
    if is_dead_hub_url(url):
        return []
    if "vikingfile.com" in low and "/f/" in low:
        return _viking(s, url)
    if "kmhd.eu" in low:
        return _kmhd(s, url) or [url]
    if host.endswith("cinecloud.top") and "/f/" in low:
        try:
            d = _cinecloud_direct(s, url)
        except Exception:
            d = None
        # Never surface the gate itself: it is a Turnstile wall, not a download.
        return [d] if d else []
    return [url]


def _run(s, items, limit, probe_final):
    out, seen, hops = [], set(), 0
    for it in items or []:
        url = it["url"] if isinstance(it, dict) else it
        if not url:
            continue
        low = url.lower()
        if UNWRAP.search(url):
            if hops < limit:
                hops += 1
                ref = it.get("_referer") if isinstance(it, dict) else None
                nxt = closer(s, url, ref)
            elif re.search(r"nexdrive|fastdl\.zip|hubcloud|hubdrive|greenmotors\.", low):
                nxt = []
            else:
                nxt = [url]
        else:
            nxt = [url]
        if probe_final:
            nxt = [u for u in nxt if _probe(s, u)]
        for u in nxt:
            if u in seen:
                continue
            seen.add(u)
            if isinstance(it, dict):
                out.append({k: v for k, v in it.items() if k != "_referer"} | {"url": u})
            else:
                out.append(u)
    return out


def _one(item, limit, probe_final):
    from scrapers import _http

    return _run(_http.session(), [item], limit, probe_final)


def expand(s, items, limit=12):
    return _run(s, items, limit, False)


def resolve_many(items, limit=12, deadline=None, workers=4, probe_final=True):
    items = list(items or [])
    if not items:
        return []
    full = list(items)
    n = min(workers, len(full))

    def work(idx):
        _local.deadline = deadline
        try:
            return idx, _one(full[idx], limit, probe_final)
        finally:
            _local.deadline = None

    parts = {}
    pool = ThreadPoolExecutor(max_workers=n)
    try:
        futs = {pool.submit(work, i): i for i in range(len(full))}
        harvest_deadline = (deadline + 2.0) if deadline is not None else None
        timeout = None
        if harvest_deadline is not None:
            timeout = max(0.0, harvest_deadline - time.monotonic())
        try:
            for f in as_completed(futs, timeout=timeout):
                try:
                    idx, res = f.result()
                    parts[idx] = res
                except Exception:
                    continue
        except Exception:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    out, seen = [], set()
    for i in range(len(full)):
        for x in parts.get(i, []):
            u = x["url"] if isinstance(x, dict) else x
            if not u or u in seen:
                continue
            seen.add(u)
            out.append(x)
    return out
