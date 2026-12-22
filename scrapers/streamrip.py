import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from scrapers import _http as requests
from scrapers._tags import tags_from

BASE = "https://streamrip.fun"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 6
MAX_ITEMS = 12
BUDGET_S = 8.3
PACE_S = 0.3


def _remaining(deadline, cap):
    left = deadline - time.monotonic()
    return left if left < cap else cap


def _entries(html):
    soup = BeautifulSoup(html or "", "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href.startswith("/get?t=") or href in seen:
            continue
        seen.add(href)
        leaves = [
            re.sub(r"\s+", " ", sp.get_text(" ", strip=True))
            for sp in a.find_all("span")
            if not sp.find("span")
        ]
        leaves = [x for x in leaves if x]
        if not leaves:
            continue
        badge = leaves[0]
        source = leaves[1] if len(leaves) > 1 else ""
        if len(leaves) >= 4:
            langs, size = leaves[2], leaves[3]
        elif len(leaves) == 3:
            langs, size = "", leaves[2]
        else:
            langs, size = "", ""
        out.append({"tok": href, "badge": badge, "source": source, "langs": langs, "size": size})
    return out


def _hub_links(s, url, deadline):
    left = _remaining(deadline, TIMEOUT)
    if left <= 0.4:
        return []
    try:
        r = s.get(url, headers={**HEADERS, "Referer": BASE + "/"}, timeout=left)
        html = r.text or ""
        m = re.search(r"\bS\s*=\s*(\{.*?\});", html, re.S)
        if not m:
            return []
        state = json.loads(m.group(1))
    except Exception:
        return []
    if not isinstance(state, dict) or str(state.get("state") or "").lower() != "ready":
        return []
    links = [x for x in (state.get("links") or []) if isinstance(x, str) and x.startswith("http")]
    if not links and isinstance(state.get("link"), str) and state["link"].startswith("http"):
        links = [state["link"]]
    return links


def _alive(url, deadline):
    left = _remaining(deadline, 4.0)
    if left <= 0.4:
        return False
    s = requests.session()
    try:
        r = s.get(
            url,
            headers={"User-Agent": UA, "Accept": "*/*", "Range": "bytes=0-0"},
            timeout=left,
            allow_redirects=True,
            stream=True,
        )
    except Exception:
        return False
    try:
        code = int(getattr(r, "status_code", 0) or 0)
        if code not in (200, 206):
            return False
        ct = str(r.headers.get("content-type") or "").lower()
        if re.search(r"text/html|application/json|text/xml|application/xml", ct):
            return False
        try:
            next(r.iter_content(16), b"")
        except Exception:
            pass
        return True
    finally:
        try:
            r.close()
        except Exception:
            pass


def _follow(loc, meta, deadline):
    s = requests.session()
    host = (urlparse(loc).hostname or "").lower()
    urls = _hub_links(s, loc, deadline) if host == "hubcloud.mov" or host.endswith(".hubcloud.mov") else [loc]
    out = []
    for u in urls:
        if _alive(u, deadline):
            out.append((u, meta))
    return out


def _name_for(url, meta):
    try:
        base = unquote(urlparse(url).path.rstrip("/").split("/")[-1]).replace("+", " ")
    except Exception:
        base = ""
    base = re.sub(r"\s+", " ", base).strip()
    if any(ch in base for ch in ("Ã", "Â", "Ð", "Ñ")):
        try:
            fixed = base.encode("latin-1").decode("utf-8")
            if fixed:
                base = fixed
        except Exception:
            pass
    if len(base) > 8 and re.search(r"\.(?:mkv|mp4|avi|m2ts|webm|zip|rar|iso)(?:\.zip)?$", base, re.I):
        return base[:220]
    parts = [meta.get("source"), meta.get("badge"), meta.get("langs")]
    size = meta.get("size") or ""
    if size and size.lower() != "size unknown":
        parts.append(size)
    label = " ".join(p for p in parts if p).strip()
    return label[:220]


def _hunt(path):
    deadline = time.monotonic() + BUDGET_S
    page_url = BASE + path
    s = requests.session()
    left = _remaining(deadline, TIMEOUT)
    if left <= 0.5:
        return []
    try:
        r = s.get(page_url, headers=HEADERS, timeout=left)
    except Exception:
        return []
    if r.status_code != 200 or not r.text:
        return []
    entries = _entries(r.text)[:MAX_ITEMS]
    if not entries:
        return []

    pool = ThreadPoolExecutor(max_workers=4)
    futs = []
    try:
        for i, e in enumerate(entries):
            left = _remaining(deadline, TIMEOUT)
            if left <= 0.6:
                break
            try:
                t = s.get(
                    BASE + e["tok"],
                    headers={**HEADERS, "Referer": page_url},
                    timeout=left,
                    allow_redirects=False,
                )
            except Exception:
                break
            code = int(getattr(t, "status_code", 0) or 0)
            loc = (t.headers.get("location") or "").strip() if code in (301, 302, 303, 307, 308) else ""
            if loc.startswith("http"):
                futs.append(pool.submit(_follow, loc, e, deadline))
            if i + 1 < len(entries):
                pause = _remaining(deadline, PACE_S)
                if pause <= 0.1:
                    break
                time.sleep(max(0.0, pause))
        results = []
        for f in futs:
            wait_s = _remaining(deadline, 3.0) + 0.2
            try:
                results.extend(f.result(timeout=max(0.05, wait_s)))
            except Exception:
                pass
    finally:
        pool.shutdown(wait=False)

    out, seen = [], set()
    for url, meta in results:
        if not url or url in seen:
            continue
        seen.add(url)
        name = _name_for(url, meta)
        tags = tags_from(meta.get("badge"), meta.get("langs"), meta.get("size"), meta.get("source"), name)
        out.append({"url": url, "name": name[:220], "tags": tags})
    return out


def _tmdb_path(tmdb_id):
    t = str(tmdb_id or "").strip()
    return t if re.fullmatch(r"\d+", t) else ""


def dlmovie(title, year=None, tmdb_id=None, imdb_id=None):
    tid = _tmdb_path(tmdb_id)
    if not tid:
        return []
    try:
        return _hunt(f"/movie/{tid}")
    except Exception:
        return []


def dlseries(title, season, year=None, tmdb_id=None, imdb_id=None):
    return


def dlseriesepisode(title, season, episode, year=None, tmdb_id=None, imdb_id=None):
    tid = _tmdb_path(tmdb_id)
    if not tid:
        return []
    try:
        return _hunt(f"/tv/{tid}/{int(season or 1)}/{int(episode or 1)}")
    except Exception:
        return []


if __name__ == "__main__":
    import json
    from pathlib import Path

    base = Path(__file__).resolve().parent
    avatar = json.loads((base / "avatar.json").read_text())
    bb = json.loads((base / "breaking_bad.json").read_text())
    bb_s1 = json.loads((base / "breaking_bad_s1.json").read_text())
    print("avatar", dlmovie(avatar["title"], year=int(avatar["release_date"][:4]), tmdb_id=avatar["id"], imdb_id=avatar.get("imdb_id")))
    print("breaking_bad_s1", dlseries(bb["name"], 1, year=int(bb["first_air_date"][:4]), tmdb_id=bb["id"], imdb_id=(bb.get("external_ids") or {}).get("imdb_id")))
    print("breaking_bad_s1e5", dlseriesepisode(bb["name"], 1, 5, year=int(bb["first_air_date"][:4]), tmdb_id=bb["id"], imdb_id=(bb.get("external_ids") or {}).get("imdb_id")))
