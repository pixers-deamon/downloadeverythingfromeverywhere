FROM node:22-bookworm-slim AS web

WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./

ARG NEXT_PUBLIC_TMDB_TOKEN=
ARG NEXT_PUBLIC_SCRAPE_API=/scrape
ARG NEXT_PUBLIC_TURNSTILE_SITE_KEY=
ENV NEXT_PUBLIC_TMDB_TOKEN=$NEXT_PUBLIC_TMDB_TOKEN \
    NEXT_PUBLIC_SCRAPE_API=$NEXT_PUBLIC_SCRAPE_API \
    NEXT_PUBLIC_TURNSTILE_SITE_KEY=$NEXT_PUBLIC_TURNSTILE_SITE_KEY \
    NEXT_TELEMETRY_DISABLED=1
RUN npm run build && npm prune --omit=dev


FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    MALLOC_ARENA_MAX=2 \
    PORT=7860 \
    DEFE_CONCURRENCY=4 \
    DEFE_LANES=4 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DEFE_CF_BROWSER=1 \
    NODE_OPTIONS=--max-old-space-size=160

COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=caddy:2 /usr/bin/caddy /usr/bin/caddy

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY api/requirements.txt api/requirements.txt
RUN pip install -r api/requirements.txt
RUN patchright install --with-deps chromium

COPY api api
COPY scrapers scrapers
COPY --from=web /app/web /app/web
COPY Caddyfile docker-entrypoint.sh ./
RUN sed -i 's/\r$//' docker-entrypoint.sh && chmod +x docker-entrypoint.sh

EXPOSE 7860
CMD ["/app/docker-entrypoint.sh"]
