"""Follow public download hops toward direct file URLs. No captcha/shortener bypass."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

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
    r"fastdl\.zip/embed|greenmotors\.",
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


def _probe(s, url):
    """Range GET a final file URL. Keep on network failure; drop 4xx/5xx/HTML."""
    r = _get(s, url, timeout=5, headers={"Range": "bytes=0-0", "Accept": "*/*"}, allow_redirects=True)
    if r is None:
        return True
    code = int(getattr(r, "status_code", 0) or 0)
    if code not in (200, 206):
        return False
    ct = str(r.headers.get("content-type") or "").lower()
    return not re.search(r"text/html|application/json|text/xml|application/xml", ct)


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


def _gdflix(s, url):
    r = _get(s, url)
    if not r or r.status_code != 200:
        return []
    html = r.text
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
    r = _get(s, url, allow_redirects=True, headers={"Range": "bytes=0-0"})
    if not r:
        return [url]
    final = r.url or url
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
        return _gdflix(s, url) or [url]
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
    with ThreadPoolExecutor(max_workers=n) as pool:
        for idx, res in pool.map(work, range(len(full))):
            parts[idx] = res
    out, seen = [], set()
    for i in range(len(full)):
        for x in parts.get(i, []):
            u = x["url"] if isinstance(x, dict) else x
            if not u or u in seen:
                continue
            seen.add(u)
            out.append(x)
    return out
