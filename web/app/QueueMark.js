"use client";

import { useEffect, useState } from "react";
import { SCRAPE_API } from "../lib/scrape-api.js";

function cachedName(l) {
  let s = l.title || "untitled";
  if (l.year) s += ` (${l.year})`;
  if (l.mode === "series" && l.season != null) s += ` S${l.season}`;
  if (l.mode === "episode") {
    if (l.season != null && l.episode != null) s += ` S${l.season}E${l.episode}`;
    else if (l.season != null) s += ` S${l.season}`;
  }
  return s;
}

function agoText(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  return `${Math.floor(m / 60)}h ago`;
}

export default function QueueMark() {
  const [q, setQ] = useState(null);
  useEffect(() => {
    let gone = false;
    const tick = () => {
      fetch(`${SCRAPE_API}/queue`, { cache: "no-store" })
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
        .then((d) => {
          if (!gone) setQ({ n: Number(d.shortest) || 0, latest: d.latest || null });
        })
        .catch(() => {});
    };
    tick();
    const id = setInterval(tick, 2000);
    return () => {
      gone = true;
      clearInterval(id);
    };
  }, []);
  if (q == null) return null;

  const { n, latest } = q;
  const name = latest ? cachedName(latest) : "";
  const siteLabel = latest && latest.sites === 1 ? "site" : "sites";
  const age = latest ? agoText(latest.age) : "";
  const href =
    latest && latest.mal_id != null
      ? `/a/${encodeURIComponent(String(latest.mal_id))}`
      : latest && latest.tmdb_id != null
        ? `/${latest.mode === "movie" ? "m" : "s"}/${encodeURIComponent(String(latest.tmdb_id))}`
        : null;
  const tip = latest
    ? `${n} hunt${n === 1 ? "" : "s"} waiting in the scrape queue. Last cached: ${name} (${latest.sites} ${siteLabel}, ${latest.links} cached ${latest.links === 1 ? "link" : "links"}, ${age}).`
    : `${n} hunt${n === 1 ? "" : "s"} waiting in the scrape queue.`;

  return (
    <span className="queue-mark" title={tip}>
      <span className={`queue-now${n > 0 ? " busy" : ""}`}>
        <span className="queue-dot" aria-hidden="true" />
        {n} in queue
      </span>
      {latest ? (
        <span className="queue-last">
          <span className="queue-last-label">last cached:</span>
          {href ? (
            <a className="queue-last-title" href={href}>
              {name}
            </a>
          ) : (
            <span className="queue-last-title">{name}</span>
          )}
          <span className="queue-meta">
            · {latest.sites} {siteLabel} · {age} ·{" "}
            <a href="/recent">all recent</a>
          </span>
        </span>
      ) : null}
    </span>
  );
}
