import re
import time
from urllib.parse import quote_plus, unquote, urljoin

from bs4 import BeautifulSoup

from scrapers import _http as requests
from scrapers._resolve import resolve_many
from scrapers._tags import item as tag_item

BASE = "https://cinefreak.net"
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}
TIMEOUT = 20
BUDGET_S = 8.0
BUDGET_EPISODE_S = 30.0
# Browser-unlocked gates take ~15-25s each; only spend that when allowed.
BUDGET_BROWSER_S = 90.0
EP_ROW = re.compile(r"^(es|ps)(\d+)e(\d+)(?:-(\d+))?$", re.I)


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _get(s, url, headers=None, **kw):
    hdrs = dict(UA)
    if headers:
        hdrs.update(headers)
    try:
        r = s.get(url, headers=hdrs, timeout=TIMEOUT, **kw)
    except Exception:
        return None
    if int(getattr(r, "status_code", 0) or 0) != 200:
        return None
    if "Just a moment" in (r.text or "")[:2000]:
        return None
    return r


def _search(s, q):
    url = f"{BASE}/search-api.php?q={quote_plus(q)}&pg=1"
    headers = {"Accept": "application/json", "Referer": f"{BASE}/fast-search/"}
    r = _get(s, url, headers={**UA, **headers})
    if r is None:
        return []
    try:
        data = r.json()
    except Exception:
        return []
    rows = data.get("results") if isinstance(data, dict) else None
    return rows if isinstance(rows, list) else []


def _seasons_of(text):
    found = set()
    for m in re.finditer(r"seasons?\s*(\d{1,2})", text or "", re.I):
        found.add(int(m.group(1)))
    for m in re.finditer(r"\bS(\d{1,2})(?:E\d{1,3})?\b", text or "", re.I):
        found.add(int(m.group(1)))
    return found


def _pick(s, title, year=None, season=None):
    rows = _search(s, title)
    if year and not rows:
        rows = _search(s, f"{title} {year}")
    if not rows:
        # fuzzy fallback: drop a trailing vowel (Ghumpori/Ghumpuri-style
        # transliteration); Typesense ranks by token match, so one miss
        # often means the spelling differs by a vowel.
        for w in re.findall(r"\b\w{5,}\b", title or ""):
            if w[-1].lower() in "aeiou":
                alt = re.sub(rf"\b{re.escape(w)}\b", w[:-1] + ("i" if w[-1].lower() != "i" else "e"), title, flags=re.I)
                rows = _search(s, alt)
                if rows:
                    break
    wt = _norm(title)
    best, best_score = None, -1
    for it in rows:
        t = str(it.get("t") or "")
        slug = str(it.get("l") or "")
        if not slug or wt not in _norm(t + " " + slug):
            continue
        cat = str(it.get("c") or "").lower()
        seasons = _seasons_of(t)
        score = 0
        if _norm(t).startswith(wt):
            score += 3
        if year and str(year) in t:
            score += 2
        if season is None:
            if seasons:
                score -= 5
            if "web-series" in cat:
                score -= 3
        else:
            if seasons and int(season) not in seasons:
                continue
            if seasons == {int(season)}:
                score += 3
            if "web-series" in cat:
                score += 2
        if score > best_score:
            best, best_score = slug, score
    return f"{BASE}/{unquote(best)}/" if best else None


def _post(s, title, year=None, season=None):
    url = _pick(s, title, year=year, season=season)
    if not url:
        return None
    r = _get(s, url)
    return BeautifulSoup(r.text, "html.parser") if r else None


def _dedupe(items):
    seen, out = set(), []
    for it in items:
        if it["url"] not in seen:
            seen.add(it["url"])
            out.append(it)
    return out


def _movie_rows(soup):
    items, alts = [], []
    cur = None
    for el in soup.find_all(["h4", "a"]):
        if el.name == "h4":
            t = " ".join(el.get_text(" ", strip=True).split())
            cur = t if re.search(r"\d{3,4}p", t, re.I) else None
            continue
        classes = el.get("class") or []
        if "dlbtn-download" not in classes:
            continue
        href = (el.get("href") or "").strip()
        if not href or not href.startswith("http"):
            continue
        href = urljoin(BASE + "/", href)
        if "t.me/" in href or "cinefreak.net" in href:
            continue
        label = " ".join(el.get_text(" ", strip=True).split())
        hq = el.get("data-hq") or ""
        hs = el.get("data-hs") or ""
        name = cur or f"{label} {hq}".strip()
        items.append(tag_item(href, name, hq, hs, label))
        alt = (el.get("data-alt") or "").strip()
        if alt and alt != href:
            aq = el.get("data-aq") or "Download"
            a_name = f"{aq} {el.get('data-as') or ''}".strip()
            alts.append(tag_item(alt, a_name, aq, el.get("data-as") or ""))
    return _dedupe(items + alts)


def _row_info(el):
    txt = " ".join(el.get_text(" ", strip=True).split())
    for a in el.find_all("a"):
        t = " ".join(a.get_text(" ", strip=True).split())
        if t:
            txt = txt.replace(t, " ")
    return re.sub(r"\s+", " ", txt).strip(" -–—|")


def _series_rows(soup, title, season, episode=None, pack=True):
    sn = int(season)
    items = []
    for el in soup.select("[data-k]"):
        m = EP_ROW.match(str(el.get("data-k") or ""))
        if not m or int(m.group(2)) != sn:
            continue
        kind = m.group(1).lower()
        en = int(m.group(3))
        info = _row_info(el)
        if pack:
            if kind != "ps":
                continue
            for a in el.select("a.dlbtn-download[href]"):
                href = urljoin(BASE + "/", a["href"].strip())
                qual = " ".join(a.get_text(" ", strip=True).split())
                name = f"{title} Season {sn} Pack {qual}".strip()
                items.append(tag_item(href, name, info, qual))
        elif episode is not None:
            if kind != "es" or en != int(episode):
                continue
            for a in el.select("a.dlbtn-download[href]"):
                href = urljoin(BASE + "/", a["href"].strip())
                qual = " ".join(a.get_text(" ", strip=True).split())
                name = f"{title} S{sn:02d}E{en:02d} {qual}".strip()
                items.append(tag_item(href, name, info, qual))
        else:
            for a in el.select("a.dlbtn-download[href]"):
                href = urljoin(BASE + "/", a["href"].strip())
                qual = " ".join(a.get_text(" ", strip=True).split())
                name = f"{title} Season {sn} Episode {en} {qual}".strip()
                items.append(tag_item(href, name, info, qual))
    return _dedupe(items)


def _order_for_resolve(rows):
    def rank(r):
        n = str(r.get("name") or "") if isinstance(r, dict) else ""
        if "2160p" in n or "4K" in n:
            return (0, n)
        if "1080p" in n:
            return (1, n)
        if "720p" in n:
            return (2, n)
        if "480p" in n:
            return (3, n)
        return (4, n)

    return sorted(rows, key=rank)


def _budget_for(budget_s=None):
    if budget_s:
        return budget_s
    import os

    return BUDGET_BROWSER_S if os.environ.get("DEFE_CF_BROWSER") == "1" else BUDGET_S


def _resolve(rows, t0, budget_s=None):
    if not rows:
        return []
    try:
        return resolve_many(
            _order_for_resolve(rows),
            deadline=t0 + _budget_for(budget_s),
            workers=2,
        )
    except Exception:
        return rows


def dlmovie(title, year=None, tmdb_id=None, imdb_id=None):
    t0 = time.monotonic()
    try:
        s = requests.Session()
        soup = _post(s, title, year=year)
        rows = _movie_rows(soup) if soup else []
        return _resolve(rows, t0)
    except Exception:
        return []


def dlseries(title, season, year=None, tmdb_id=None, imdb_id=None):
    t0 = time.monotonic()
    try:
        s = requests.Session()
        soup = _post(s, title, year=year, season=season)
        if not soup:
            return []
        rows = _series_rows(soup, title, season, pack=True)
        if not rows:
            rows = _series_rows(soup, title, season, pack=False)
        if not rows:
            rows = _movie_rows(soup)
        return _resolve(rows, t0)
    except Exception:
        return []


def dlseriesepisode(title, season, episode, year=None, tmdb_id=None, imdb_id=None):
    t0 = time.monotonic()
    try:
        s = requests.Session()
        soup = _post(s, title, year=year, season=season)
        rows = _series_rows(soup, title, season, episode=episode, pack=False) if soup else []
        return _resolve(rows, t0, budget_s=BUDGET_EPISODE_S)
    except Exception:
        return []
