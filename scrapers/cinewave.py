import base64
import json
import re
import time

from scrapers import _http as requests
from scrapers._resolve import resolve_many
from scrapers._tags import tags_from

BASE = "https://hdhub.thevolecitor.qzz.io"
REF = "https://watch.cinewave.qzz.io/"
CONFIG = base64.b64encode(
    json.dumps(
        {"torbox": "unset", "qualities": "2160p,1080p,720p", "sort": "desc"},
        separators=(",", ":"),
    ).encode()
).decode()
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "cross-site",
    "Referer": REF,
}
TIMEOUT = 6
MAX_ITEMS = 10
BUDGET_S = 8.0
KEEP = ("pixeldrain.", "r2.cloudflarestorage.com", "hubcloud.")


def _items(path):
    data = None
    for attempt in range(2):
        try:
            r = requests.get(f"{BASE}/{CONFIG}/stream/{path}.json", headers=HEADERS, timeout=TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                break
        except Exception:
            pass
    if not isinstance(data, dict):
        return []
    out, seen = [], set()
    for s in data.get("streams") or []:
        if not isinstance(s, dict):
            continue
        u = (s.get("url") or s.get("externalUrl") or "").strip()
        if not u or u in seen or not any(k in u.lower() for k in KEEP):
            continue
        desc = s.get("description") or ""
        first = desc.split("\n", 1)[0].strip()
        first = re.sub(r"^(?:\s*\[[^\]]*\])+\s*", "", first).strip()
        name = re.sub(r"\s+", " ", first or (s.get("name") or "")).strip()
        if not name:
            continue
        rank = 0 if ("pixeldrain." in u or "r2.cloudflarestorage.com" in u) else 1
        seen.add(u)
        out.append({"url": u, "name": name[:220], "tags": tags_from(desc, name), "_referer": REF, "_rank": rank})
    out.sort(key=lambda x: x["_rank"])
    return out


def _hunt(path):
    t0 = time.monotonic()
    items = _items(path)
    if not items:
        return []
    items = [{k: v for k, v in it.items() if k != "_rank"} for it in items[:MAX_ITEMS]]
    return resolve_many(items, deadline=t0 + BUDGET_S, workers=4)


def dlmovie(title, year=None, tmdb_id=None, imdb_id=None):
    if not imdb_id:
        return []
    try:
        return _hunt(f"movie/{imdb_id}")
    except Exception:
        return []


def dlseries(title, season, year=None, tmdb_id=None, imdb_id=None):
    return


def dlseriesepisode(title, season, episode, year=None, tmdb_id=None, imdb_id=None):
    if not imdb_id:
        return []
    try:
        return _hunt(f"series/{imdb_id}:{int(season)}:{int(episode)}")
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
