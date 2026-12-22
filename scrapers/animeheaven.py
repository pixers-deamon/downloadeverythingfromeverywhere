import re
import time
import unicodedata

from scrapers import _http as requests
from bs4 import BeautifulSoup
from scrapers._tags import tags_from

BASE = "https://animeheaven.me"
TIMEOUT = 6
BUDGET_S = 8.2
MAX_SEARCHES = 8
MAX_PAGES = 8
CACHE_TTL = 300

ORD = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}

_search_cache = {}
_page_cache = {}
_alt_cache = {}


def _cache_get(cache, key):
    item = cache.get(key)
    if not item:
        return None
    exp, val = item
    if exp < time.time():
        cache.pop(key, None)
        return None
    return val


def _cache_put(cache, key, val, ttl=CACHE_TTL, cap=96):
    if len(cache) >= cap:
        old = sorted(cache.items(), key=lambda kv: kv[1][0])[: max(1, len(cache) - cap + 1)]
        for k, _ in old:
            cache.pop(k, None)
    cache[key] = (time.time() + ttl, val)


def _num(w):
    w = (w or "").lower()
    if w.isdigit():
        return int(w)
    if w in ROMAN:
        return ROMAN[w]
    if w in ORD:
        return ORD[w]
    m = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", w)
    return int(m.group(1)) if m else None


def _ordinal(n):
    if 10 <= n % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def _roman(n):
    return {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII", 9: "IX", 10: "X"}.get(n, str(n))


def _words(s):
    s = str(s or "").replace("×", " x ").replace("&", " and ")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    return [w for w in re.sub(r"[^a-z0-9]+", " ", s).split() if w and w != "the"]


def _parse(title):
    raw = re.sub(r"\s+", " ", str(title or "").strip())
    raw = re.sub(r",+$", "", raw)
    raw = re.sub(r",\s*[A-Za-z0-9]{1,4}\s*$", "", raw)
    year = None
    ym = re.findall(r"\(((?:19|20)\d{2})\)", raw)
    if ym:
        year = int(ym[-1])
        raw = re.sub(r"\(((?:19|20)\d{2})\)", " ", raw)
    w = _words(raw)
    season = part = None
    final = False
    if len(w) >= 2 and w[-2] == "part" and _num(w[-1]) is not None:
        part = _num(w[-1])
        w = w[:-2]
    if len(w) >= 2 and w[-2:] == ["final", "season"]:
        final = True
        w = w[:-2]
    if not final and len(w) >= 2:
        if w[-2] == "season" and _num(w[-1]) is not None:
            season = _num(w[-1])
            w = w[:-2]
        elif w[-1] == "season" and _num(w[-2]) is not None and not w[-2].isdigit():
            season = _num(w[-2])
            w = w[:-2]
    if not final and season is None and len(w) >= 2:
        last = w[-1]
        if re.fullmatch(r"[2-9]", last):
            season = int(last)
            w = w[:-1]
        elif last in ("ii", "iii", "iv", "v", "vi", "vii", "viii", "ix"):
            season = ROMAN[last]
            w = w[:-1]
    return {"tokens": w, "season": season, "part": part, "final": final, "year": year, "set": set(w)}


def _pair(q, c, year=None):
    qt, ct = q["set"], c["set"]
    if not qt or not ct:
        return -999.0, False
    inter = len(qt & ct)
    missing = len(qt - ct)
    extra = len(ct - qt)
    cov = inter / len(qt)
    score = cov * 100.0 - extra * 6.0 - missing * 45.0
    exact = not missing and not extra
    if exact:
        score += 25.0
    if q["final"]:
        score += 20.0 if c["final"] else -32.0
    elif c["final"]:
        score -= 30.0
    if q["season"] is not None:
        if c["season"] == q["season"]:
            score += 22.0
        elif c["season"] is not None:
            score -= 42.0
        else:
            score -= 20.0
    elif c["season"] is not None:
        score -= 26.0
    if q["part"] is not None:
        if c["part"] == q["part"]:
            score += 22.0
        elif c["part"] is not None:
            score -= 42.0
        else:
            score -= 20.0
    elif c["part"] is not None:
        score -= 26.0
    yr_ok = True
    qy = q["year"] or year
    if qy and c["year"]:
        try:
            diff = abs(int(qy) - c["year"])
        except Exception:
            diff = 0
        if diff <= 1:
            score += 14.0
        else:
            score -= 35.0
            yr_ok = False
    strong = bool(
        exact
        and q["final"] == c["final"]
        and q["season"] == c["season"]
        and q["part"] == c["part"]
        and yr_ok
    )
    return score, strong


def _descs(title, year=None):
    d = _parse(title)
    if year and not d["year"]:
        try:
            d["year"] = int(year)
        except Exception:
            pass
    out = [d]
    return out


def _rank(cands, q_descs, year):
    rows = []
    for slug, titles in cands.items():
        best = None
        strong = False
        min_tok = 99
        min_len = 99
        for t in titles:
            c = _parse(t)
            min_tok = min(min_tok, len(c["tokens"]))
            min_len = min(min_len, len(t))
            for q in q_descs:
                sc, st = _pair(q, c, year)
                if best is None or sc > best:
                    best = sc
                if st:
                    strong = True
        if best is None:
            continue
        rows.append((slug, round(best, 2), strong, min_tok, min_len))
    rows.sort(key=lambda x: (-x[1], x[3], x[4], x[0]))
    return [(s, sc, st) for s, sc, st, _, _ in rows]


def _transforms(x):
    res = []

    def rx(pat, repl, s):
        try:
            return re.sub(pat, repl, s, flags=re.I)
        except Exception:
            return s

    res.append(x.replace(":", " "))
    res.append(x.replace(":", ""))
    res.append(x.replace(".", ""))
    res.append(x.replace("!", ""))
    res.append(re.sub(r"\s+-\s+", " ", x))
    res.append(x.replace("–", " ").replace("—", " ").replace("×", "x").replace("&", "and"))
    res.append(x.replace("–", "-").replace("—", "-"))
    res.append(re.sub(r"[’']", "", x))
    res.append(rx(r"\b(\d+)(?:st|nd|rd|th)\s+season\b", lambda m: f"Season {m.group(1)}", x))
    res.append(
        rx(
            r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+season\b",
            lambda m: f"Season {ORD[m.group(1).lower()]}",
            x,
        )
    )
    res.append(rx(r"\bseason\s+(\d+)\b", lambda m: f"{_ordinal(int(m.group(1)))} Season", x))
    res.append(rx(r"\bseason\s+(\d+)\b", lambda m: m.group(1), x))
    res.append(rx(r"\bpart\s+(\d+)\b", lambda m: f"Part {_roman(int(m.group(1)))}", x))
    res.append(rx(r"\bpart\s+(ii|iii|iv|v|vi)\b", lambda m: f"Part {ROMAN[m.group(1).lower()]}", x))
    res.append(rx(r"(season\s+\d+|\d+(?:st|nd|rd|th)\s+season)\s+part\b", r"\1: Part", x))
    res.append(rx(r"\s*[-–]\s*part\b", ": Part", x))
    res.append(rx(r"\s*:\s*part\b", " - Part", x))
    res.append(rx(r"\bpart\s+(?:\d+|ii|iii|iv|v|vi)\b", "", x))
    res.append(rx(r"\bfinal\s+season\b", "The Final Season", x))
    res.append(rx(r"\bthe\s+final\s+season\b", "Final Season", x))
    res.append(rx(r"\bmovie\b\s*:?", " ", x))
    res.append(rx(r"\s*:?\s*\b(?:the\s+)?final\s+season\b.*$", "", x))
    res.append(rx(r"\s*:?\s*\bseason\s+\d+\b.*$", "", x))
    res.append(rx(r"\s*:?\s*\b(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+season\b.*$", "", x))
    res.append(rx(r"\s*:?\s*\bpart\s+(?:\d+|ii|iii|iv|v|vi)\b\s*$", "", x))
    res.append(rx(r"\s+[2-9]$", "", x))
    res.append(rx(r"\s+(?:ii|iii|iv|v|vi)$", "", x))
    parts = [p.strip() for p in re.split(r"\s*:\s*", x) if p.strip()]
    if len(parts) > 1:
        for i in range(1, len(parts)):
            res.append(": ".join(parts[:i]))
    return [y for y in res if y and y.strip() and y != x]


def _variants(title):
    raw = re.sub(r"\s+", " ", str(title or "").strip())
    if not raw:
        return []
    seen, out, queue = set(), [], []

    def add(x, d):
        x = re.sub(r"\s+", " ", str(x or "")).strip(" -–—:|,.")
        if len(x) < 2:
            return
        lk = x.lower()
        if lk in seen:
            return
        seen.add(lk)
        out.append(x)
        if d < 2 and len(out) < 90:
            queue.append((x, d + 1))

    add(raw, 0)
    while queue and len(out) < 90:
        cur, d = queue.pop(0)
        if d >= 2:
            continue
        for y in _transforms(cur):
            add(y, d + 1)
            if len(out) >= 90:
                break
    return out


def _search(s, q, deadline):
    key = q.strip().lower()
    hit = _cache_get(_search_cache, key)
    if hit is not None:
        return hit
    if time.time() > deadline:
        return []
    out = []
    try:
        r = s.get(
            f"{BASE}/fastsearch.php",
            params={"xhr": 1, "s": q},
            headers={"Referer": BASE + "/", "Accept": "text/html,*/*"},
            timeout=TIMEOUT,
        )
        if r.status_code == 200 and r.text:
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "anime.php?" not in href:
                    continue
                slug = href.split("anime.php?", 1)[1].split("&")[0].strip("/ ")
                nm = a.select_one(".fastname")
                title = nm.get_text(" ", strip=True) if nm else ""
                if not title:
                    img = a.find("img")
                    title = (img.get("alt") or "").strip() if img else ""
                if slug and title and "/" not in slug and "?" not in slug:
                    out.append((slug, title))
    except Exception:
        out = []
    _cache_put(_search_cache, key, out, ttl=CACHE_TTL if out else 90, cap=128)
    return out


def _page(s, slug, deadline):
    hit = _cache_get(_page_cache, slug)
    if hit is not None:
        return hit
    if time.time() > deadline:
        return None
    data = None
    try:
        r = s.get(
            f"{BASE}/anime.php?{slug}",
            headers={"Referer": BASE + "/"},
            timeout=TIMEOUT,
        )
        if r.status_code == 200 and r.text:
            soup = BeautifulSoup(r.text, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            title = re.sub(r"\s*[-|]\s*AnimeHeaven.*$", "", title, flags=re.I).strip()
            title = re.sub(r"\s+Anime$", "", title, flags=re.I).strip()
            eps = {}
            for a in soup.find_all("a", onclick=True):
                m = re.search(r"\bgate[ha]?\s*\(\s*[\"']?([A-Za-z0-9]+)", a.get("onclick") or "")
                if not m:
                    continue
                w = a.select_one(".watch2")
                num = w.get_text(" ", strip=True) if w else ""
                if num and re.fullmatch(r"\d+(?:\.\d+)?", num) and num not in eps:
                    eps[num] = m.group(1)
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            ym = re.search(r"Episodes:\s*(\d+)\s*Year:\s*(\d{4})(?:\s*-\s*(\d{4}))?", text)
            years = None
            if ym:
                y1 = int(ym.group(2))
                y2 = int(ym.group(3) or y1)
                years = (min(y1, y2), max(y1, y2))
            rel = []
            seen = set()
            for a in soup.find_all("a", href=True):
                h = a["href"]
                if "anime.php?" not in h:
                    continue
                sid = h.split("anime.php?", 1)[1].split("&")[0].strip("/ ")
                if not sid or sid == slug or sid in seen or "/" in sid or "?" in sid:
                    continue
                lab = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
                if not lab:
                    img = a.find("img")
                    lab = (img.get("alt") or "").strip() if img else ""
                if not lab:
                    continue
                seen.add(sid)
                rel.append((sid, lab))
            data = {"slug": slug, "title": title or slug, "eps": eps, "years": years, "rel": rel}
    except Exception:
        data = None
    if data is not None:
        _cache_put(_page_cache, slug, data, cap=64)
    return data


AL_QUERY = (
    "query ($q: String!) { Page(perPage: 8) { media(search: $q, type: ANIME) "
    "{ title { romaji english } synonyms startDate { year } } } }"
)


def _alts(title, year, deadline):
    key = f"{(title or '').lower()}|{year or ''}"
    hit = _cache_get(_alt_cache, key)
    if hit is not None:
        return hit
    if time.time() > deadline:
        return []
    q = _parse(title)
    qy_req = q["year"] or year
    try:
        r = requests.post(
            "https://graphql.anilist.co",
            json={"query": AL_QUERY, "variables": {"q": str(title or "")}},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=5,
        )
        media = (((r.json() or {}).get("data") or {}).get("Page") or {}).get("media") or [] if r.status_code == 200 else []
    except Exception:
        media = []
    scored = []
    for m in media:
        t = m.get("title") or {}
        names = [x for x in (t.get("romaji"), t.get("english")) if isinstance(x, str) and x.strip()]
        names += [x for x in (m.get("synonyms") or []) if isinstance(x, str) and x.strip()]
        best = None
        for n in names:
            sc, _ = _pair(q, _parse(n), qy_req)
            if best is None or sc > best:
                best = sc
        if best is None:
            continue
        my = (m.get("startDate") or {}).get("year")
        bonus = 0.0
        if qy_req and my:
            try:
                bonus = 12.0 if abs(int(qy_req) - int(my)) <= 1 else -20.0
            except Exception:
                bonus = 0.0
        scored.append((best + bonus, names))
    out = []
    if scored:
        scored.sort(key=lambda x: -x[0])
        if scored[0][0] >= 35.0:
            seen = set()
            for n in scored[0][1]:
                n = re.sub(r"\s+", " ", n).strip()
                lk = n.lower()
                if not n or lk in seen or not re.search(r"[A-Za-z]", n):
                    continue
                seen.add(lk)
                out.append(n)
            out = out[:6]
    _cache_put(_alt_cache, key, out, cap=96)
    return out


def _gather(s, title, year, deadline):
    q_descs = _descs(title, year)
    cands = {}
    seen_q = set()
    searched = 0

    def absorb(pairs):
        for slug, t in pairs or []:
            if not slug or not t:
                continue
            cands.setdefault(slug, set()).add(t)

    def ranked():
        return _rank(cands, q_descs, year)

    def top_strong():
        r = ranked()
        return bool(r and r[0][2])

    def harvest(limit):
        r = ranked()
        used = 0
        for slug, sc, _ in r:
            if used >= limit or time.time() > deadline:
                break
            if sc < 10:
                continue
            pg = _page(s, slug, deadline)
            if pg:
                absorb(pg["rel"])
                used += 1

    def try_title(t, cap):
        nonlocal searched
        for v in _variants(t):
            if searched >= cap or time.time() > deadline:
                break
            lk = v.lower()
            if lk in seen_q:
                continue
            seen_q.add(lk)
            searched += 1
            absorb(_search(s, v, deadline))
            if top_strong():
                return True
        return False

    if try_title(title, MAX_SEARCHES):
        return cands, q_descs, ranked()
    if cands and time.time() < deadline:
        harvest(2)
        if top_strong():
            return cands, q_descs, ranked()
    alts = _alts(title, year, deadline)
    added = False
    for alt in alts:
        for d in _descs(alt):
            if not any(
                d["tokens"] == x["tokens"]
                and d["season"] == x["season"]
                and d["part"] == x["part"]
                and d["final"] == x["final"]
                for x in q_descs
            ):
                q_descs.append(d)
                added = True
    if alts and time.time() < deadline:
        alt_cap = searched + 5
        for alt in alts:
            if searched >= alt_cap or time.time() > deadline:
                break
            if try_title(alt, min(alt_cap, MAX_SEARCHES + 6)):
                return cands, q_descs, ranked()
        if time.time() < deadline:
            harvest(2)
    if (added or cands) and time.time() < deadline and not top_strong():
        harvest(1)
    return cands, q_descs, ranked()


def _gate(s, slug, key):
    headers = {
        "Referer": f"{BASE}/anime.php?{slug}",
        "Origin": BASE,
        "Cookie": f"key={key}",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Cache-Control": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
    }
    html = ""
    try:
        r = s.get(f"{BASE}/gate.php", params={"key": key}, headers=headers, timeout=TIMEOUT)
        if r.status_code == 200 and r.text:
            html = r.text
    except Exception:
        return []
    if not html:
        return []
    plain = re.sub(r"<[^>]+>", " ", html)
    if re.search(r"watch\s+episode\s+on\s+animeheaven\.me", plain, re.I):
        try:
            r = s.get(
                f"{BASE}/gate.php",
                params={"key": key},
                headers={"Referer": BASE + "/", "Cookie": f"key={key}"},
                timeout=TIMEOUT,
            )
            html = r.text if r.status_code == 200 else ""
        except Exception:
            html = ""
        if not html:
            return []
    out, seen = [], set()
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if href.startswith("//"):
            href = "https:" + href
        if not href.startswith("https://"):
            continue
        if "gate.php" in href:
            continue
        label = a.get_text(" ", strip=True)
        if not re.search(r"download", label, re.I) and not re.search(r"\bdwn\s*\(", str(a), re.I):
            continue
        if href in seen:
            continue
        seen.add(href)
        out.append(href)
    mp4 = [u for u in out if ".mp4" in u.lower()]
    return mp4 or out


def _year_ok(years, year):
    if not years or not year:
        return True
    try:
        y = int(year)
    except Exception:
        return True
    return years[0] - 1 <= y <= years[1] + 1


def _rows(s, pg, key, season, episode):
    urls = _gate(s, pg["slug"], key)
    if not urls:
        return []
    base = re.sub(r"\s+", " ", pg.get("title") or "").strip()
    base = re.sub(r"\s*[-–—:|]+\s*$", "", base)
    sn = int(season or 1)
    ep = int(episode or 1)
    label = f"{base} S{sn:02d}E{ep:02d}".strip()
    return [{"url": u, "name": label, "tags": tags_from(label, u)} for u in urls]


def _lookup(title, season, episode, year, movie):
    deadline = time.time() + BUDGET_S
    s = requests.session()
    cands, q_descs, ranked = _gather(s, title, year, deadline)
    if not ranked and time.time() < deadline:
        # last resort: generic base-title search after AniList miss during cold start
        ranked = _rank(cands, q_descs, year)
    if not ranked:
        return []
    want = str(int(episode))
    fallback = None
    fetched = 0
    for slug, sc, strong in ranked:
        if fetched >= MAX_PAGES or time.time() > deadline:
            break
        if sc < 0 and fallback is not None:
            break
        pg = _page(s, slug, deadline)
        if not pg:
            continue
        fetched += 1
        eps = pg.get("eps") or {}
        if want not in eps:
            continue
        yr_ok = _year_ok(pg.get("years"), year)
        single = len(eps) == 1
        if movie and not single:
            if yr_ok and fallback is None:
                fallback = (pg, eps[want], yr_ok)
            elif fallback is None:
                fallback = (pg, eps[want], yr_ok)
            continue
        if yr_ok:
            return _rows(s, pg, eps[want], season, episode)
        if fallback is None or (not fallback[2] and yr_ok):
            fallback = (pg, eps[want], yr_ok)
    if fallback is not None:
        pg, key, _ = fallback
        return _rows(s, pg, key, season, episode)
    return []


def dlmovie(title, year=None, tmdb_id=None, imdb_id=None):
    try:
        return _lookup(title, 1, 1, year, True)
    except Exception:
        return []


def dlseries(title, season, year=None, tmdb_id=None, imdb_id=None):
    return


def dlseriesepisode(title, season, episode, year=None, tmdb_id=None, imdb_id=None):
    try:
        return _lookup(title, season, episode, year, False)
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
    print("frieren_s1e1", dlseriesepisode("Sousou no Frieren", 1, 1, year=2023))
    print("your_name", dlmovie("Kimi no Na wa.", year=2016))
