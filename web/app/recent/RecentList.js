"use client";

import { useEffect, useState } from "react";
import { isBlocked } from "../../lib/blocked.js";
import { loadAnime, loadMovie, loadTv } from "../../lib/tmdb-client.js";
import { SCRAPE_API } from "../../lib/scrape-api.js";
import QueueMark from "../QueueMark.js";

function agoText(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

function routeOf(item) {
  if (item.mal_id != null) return ["a", String(item.mal_id)];
  if (item.tmdb_id != null) return [item.mode === "movie" ? "m" : "s", String(item.tmdb_id)];
  return [null, null];
}

function kindOf(item) {
  if (item.mal_id != null) return "anime";
  if (item.mode === "movie") return "movie";
  if (item.mode === "episode") return "episode";
  return "tv";
}

function titleOf(item) {
  let s = item.title || "untitled";
  if (item.mode === "series" && item.season != null) s += ` S${item.season}`;
  if (item.mode === "episode") {
    if (item.season != null && item.episode != null) s += ` S${item.season}E${item.episode}`;
    else if (item.season != null) s += ` S${item.season}`;
  }
  return s;
}

function metaOf(item) {
  const bits = [kindOf(item)];
  if (item.year) bits.push(String(item.year));
  bits.push(`${item.links} link${item.links === 1 ? "" : "s"}`);
  bits.push(`${item.sites} site${item.sites === 1 ? "" : "s"}`);
  bits.push(agoText(item.age));
  return bits.join(" · ");
}

export default function RecentList() {
  const [items, setItems] = useState([]);
  const [state, setState] = useState("loading");

  useEffect(() => {
    let gone = false;
    const tick = () => {
      fetch(`${SCRAPE_API}/recent?limit=48`, { cache: "no-store" })
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
        .then((d) => {
          if (gone) return;
          const rows = Array.isArray(d?.items) ? d.items : [];
          setItems(rows);
          setState(rows.length ? "ready" : "empty");
        })
        .catch(() => {
          if (!gone) setState((s) => (s === "ready" ? s : "error"));
        });
    };
    tick();
    const id = setInterval(tick, 3000);
    return () => {
      gone = true;
      clearInterval(id);
    };
  }, []);

  useEffect(() => {
    let gone = false;
    const missing = items.filter((it) => it.poster == null);
    if (!missing.length) return undefined;
    let live = true;
    (async () => {
      const byKey = new Map();
      const need = [];
      for (const it of missing) {
        const [route, id] = routeOf(it);
        if (!route) continue;
        const k = `${route}/${id}`;
        if (!byKey.has(k)) {
          byKey.set(k, { route, id, rows: [] });
          need.push(k);
        }
        byKey.get(k).rows.push(it);
      }
      await Promise.all(
        need.map(async (k) => {
          const g = byKey.get(k);
          try {
            const data =
              g.route === "m"
                ? await loadMovie(g.id)
                : g.route === "a"
                  ? await loadAnime(g.id)
                  : await loadTv(g.id);
            const poster = data?.poster || data?.backdrop || null;
            if (poster) {
              for (const row of g.rows) row.poster = poster;
            }
          } catch {}
        }),
      );
      if (!gone && live) setItems((cur) => [...cur]);
    })();
    return () => {
      live = false;
    };
  }, [items]);

  return (
    <div id="wrap">
      <header id="header">
        <h1>
          <a href="/">downloadeverythingfromeverywhere</a>
          {" • "}
          <a href="/suggest">suggest</a>
          {" • "}
          <a href="/recent">last cache</a>
        </h1>
        <a href="/guide" className="site-guide-link">
          site guide
        </a>
        <QueueMark />
      </header>

      <h2 className="status">last cache</h2>
      {state === "loading" ? <p className="status">loading…</p> : null}
      {state === "error" ? <p className="status">could not load recent cache.</p> : null}
      {state === "empty" ? <p className="status">no cached titles yet — run a search to fill this list.</p> : null}
      {items.length ? (
        <ul className="recent-list">
          {items.map((it, idx) => {
            const [route, id] = routeOf(it);
            const blocked = route ? isBlocked(route, id) : false;
            const inner = (
              <>
                {it.poster ? (
                  <img
                    src={it.poster}
                    alt={`Free download ${it.title || "untitled"}${it.year ? ` (${it.year})` : ""}`}
                    width={56}
                    height={84}
                    loading="lazy"
                  />
                ) : (
                  <span className="recent-empty" aria-hidden="true">
                    {titleOf(it).slice(0, 1).toUpperCase()}
                  </span>
                )}
                <span className="recent-info">
                  <span className="name">
                    {titleOf(it)}
                    {it.year ? ` (${it.year})` : ""}
                  </span>
                  <span className="meta">{metaOf(it)}</span>
                </span>
              </>
            );
            return (
              <li key={`${it.mode}-${it.tmdb_id ?? it.mal_id ?? ""}-${idx}`}>
                {route && !blocked ? (
                  <a href={`/${route}/${id}`} className="recent-row">
                    {inner}
                  </a>
                ) : (
                  <div className="recent-row blocked">{inner}</div>
                )}
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
