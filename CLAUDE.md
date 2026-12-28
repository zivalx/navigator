# Navigator

Personal finance hub: portfolio tracking, real-time market data, news with sentiment,
and watchlists. Backend is FastAPI/Postgres/Redis; frontend is React/Vite/TypeScript.

## Repo layout

```
backend/app/
  routers/     # FastAPI endpoints (assets, portfolio, watchlist, markets, news, alerts, export, health)
  services/    # business logic (market_data, portfolio, fx, news, indicators, eod, sessions, health)
  providers/   # thin adapters over the shared `connectors` library (yahoo, coingecko,
               # polygon, finnhub, alphavantage, cnn, alternative_me, exchangerate,
               # marketaux, sp500); no HTTP of their own. telegram.py (outbound) is the
               # one exception
  source_store.py  # DbStatusStore: connectors circuit breaker state in the DB
  tasks/       # APScheduler jobs (scheduler.py), leader election (leader.py), heartbeats (heartbeat.py)
  locks.py, migrate.py, legacy_schema.py   # advisory-lock keys, `python -m app.migrate`, legacy-DB adoption
  models/ schemas/  # SQLAlchemy models, Pydantic schemas
  config.py    # Settings (env-driven), database.py, cache.py, main.py
backend/alembic/versions/   # schema revisions (Alembic owns the Postgres schema)
backend/scripts/   # one-off ops scripts (audit_asset_currencies.py, convert_yield_alerts.py, link_companies.py)
backend/seed.py, seed_watchlists.py   # sample data
frontend/src/
  pages/       # Dashboard (Index.tsx), Portfolio, Watchlist, Markets, Heatmap, Settings
  components/  # feature folders: dashboard, portfolio, watchlist, markets, heatmap, settings, layout, common, ui (shadcn)
  contexts/    # ThemeContext, PortfolioContext, MarketCardsContext
  hooks/ lib/  # useIndicatorPrefs, api.ts (fetch client), types.ts
docs/superpowers/specs/   # design docs for recent features (P&L, market indicators)
```

## Running locally

Backend (from `backend/`):
```bash
cp .env.example .env        # fill in API keys (all optional, see below)
docker-compose up -d        # postgres:15, redis:7, and the api container (entrypoint migrates first)
docker-compose exec api python seed.py          # sample assets/holdings
docker-compose exec api python seed_watchlists.py  # optional sample watchlists
```
This starts the API on **port 7000** (`docker-compose.yml` maps `7000:7000`; `Dockerfile`
CMD runs `uvicorn app.main:app --host 0.0.0.0 --port 7000`). Docs at
`http://localhost:7000/docs`, health at `/health` (shallow) and `/health/deep`.

**Alembic owns the Postgres schema.** `docker-entrypoint.sh` runs `python -m app.migrate`
before the app starts; a failed migration exits the container. `init_db()` does no DDL on
Postgres: it only raises if the DB revision is not the code's head (SQLite, used by tests,
still uses `create_all()`).

Local (non-Docker) alternative: `pip install -r requirements.txt`, run Postgres/Redis
yourself, then **`python -m app.migrate`** (re-run it after every pull that adds a
revision), `python seed.py` (needs the schema, so migrate first), then
`uvicorn app.main:app --reload --port 7000`.

Frontend (from `frontend/`):
```bash
npm install
npm run dev      # vite dev server on port 7070
```
Other scripts: `npm run build`, `npm run build:dev`, `npm run lint`, `npm run preview`.

Note: `README.md` and `BACKEND_SETUP.md` reference port 8000 / localhost:5173 —
that's stale. The actual configured ports (per `vite.config.ts` and
`backend/docker-compose.yml`) are **backend 7000, frontend 7070**.

## Frontend → backend wiring

`frontend/vite.config.ts` proxies `/api` to `http://localhost:7000`; the dev server
itself listens on port 7070. `frontend/src/lib/api.ts` calls relative paths
(`/api/...`) via a small `fetch` wrapper — no base URL config needed in the frontend.
`config.py`'s `cors_origins` includes `5173, 7070, 3000, 3002` for flexibility across
dev setups, but 7070 is what's actually wired up.

## Environment variables

All API keys are optional — the app works keyless using Yahoo Finance (quotes,
indices, search, movers) and CoinGecko (crypto) as the no-key defaults. Keys add
fallback providers / features, none are required to run:
- `POLYGON_API_KEY` — stock/ETF quote fallback after Yahoo, and US movers after Alpha Vantage
- `FINNHUB_API_KEY` — last live quote fallback (see the fallback chains below); no movers
- `ALPHA_VANTAGE_API_KEY` — first US movers source only; no quotes
- `MARKETAUX_API_KEY` — news with sentiment (news router degrades without it)
- `EXCHANGERATE_API_KEY` — live FX fallback behind Yahoo `{CCY}=X` (keyless v4 tier used without it)
- `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` — reserved for future AI features, not yet wired into any router/service
- `DATABASE_URL`, `REDIS_URL` — default to the docker-compose service names/ports
- `SCHEDULER_ENABLED` — default `true`; `false` skips the scheduler leader loop entirely
  (this process runs no jobs), e.g. for a second API process or a one-off shell
- `YAHOO_REQUESTS_PER_SECOND` (default 8, outbound Yahoo pacing), `YAHOO_MAX_CONCURRENCY`
  (default 8)
- `PROVIDER_WAIT_SECONDS` — default 5; bounds paced quote fallbacks, the sentiment
  indicators and the ExchangeRate-API fallback (see Source layer below)
- `CRITICAL_SOURCES` — comma-separated source names, default empty; see Health below
- `EXPORT_TOKEN` — `X-Export-Token` for `GET /api/export/positions` (trender); empty = 503
- `CORS_ORIGINS` — comma-separated list, see `config.py`

See `backend/.env.example` for the full list and `backend/app/config.py` (`Settings`)
for defaults.

## Architecture conventions

- **router → service → provider**: routers (`app/routers/*.py`) stay thin — they parse
  params and call a service; services (`app/services/*.py`) hold business logic and
  orchestrate providers; providers (`app/providers/*.py`) are the only door to external
  APIs.
- **Source layer**: all inbound data comes through the `connectors` library
  (github.com/zivalx/collectors), pinned in `backend/requirements.txt` as a tag tarball
  with the `yahoo-bulk` extra; to bump it, change the tag in that URL, reinstall and run
  the tests. Do not add HTTP calls to Navigator: add or fix the connector upstream.
  Adapters only map connector records to Navigator's dicts. Connector errors
  (`connectors.SourceError` subclasses) propagate: never turn them into `ValueError`, and
  never return a price of 0 (a quote with no usable price raises `BadData`). The connector
  paces each source at its free-tier rate (Yahoo: `YAHOO_REQUESTS_PER_SECOND`), retries,
  and runs a circuit breaker whose state is in table `source_status`
  (`source_store.DbStatusStore`, wired by `configure_sources()` in the app lifespan), so it
  survives restarts and is shared by the gunicorn workers. A store outage does not fail
  source calls. While a source cools down its calls raise `SourceCoolingDown` and the
  fallback chain moves on. Because pacing can queue a caller for a long time, each
  CoinGecko, Polygon and Finnhub quote call in the fallback chain is bounded by
  `PROVIDER_WAIT_SECONDS` (`services/waits.bounded`); so are the CNN and alternative.me
  sentiment indicators (a timeout is the indicator's `error`, nothing cached) and the
  ExchangeRate-API FX fallback (a timeout falls through to the `fx_rates` row). The CNN,
  alternative.me, ExchangeRate-API and MarketAux connector configs use a 10 s request
  timeout (Yahoo's default is already 10 s). CoinGecko's free-tier pacing (1 call per
  2 s) makes each uncached crypto quote wait its turn; batching the held coins into one
  call is a known follow-up.
- **Provider fallback chains** live in `services/market_data.py`: crypto tries
  CoinGecko then Yahoo `<SYM>-USD`; stocks/ETFs/indices try Yahoo; stocks/ETFs (not
  indices) then try Polygon. Finnhub is the last live provider for every asset type,
  crypto and indices included (for funds it is the only one). Polygon and Finnhub are
  used only when the asset is USD-listed or unknown (no asset row). Known gap: Finnhub is
  called with the bare ticker, so a crypto symbol could match an unrelated equity. DB
  price snapshots are the last-resort fallback. US movers try Alpha Vantage, then Polygon (each counts only with both lists
  non-empty), then a curated Yahoo list; IL movers are Yahoo only. A Yahoo scan must quote
  at least 75% of its tickers (`MOVERS_MIN_FRACTION`). A failed scan writes nothing, so the
  fresh and `:stale` cache copies stay. Live FX: Yahoo `{CCY}=X`, then ExchangeRate-API,
  then the latest `fx_rates` row.
- **News**: `GET /api/news/sync` answers HTTP 502 `news source unavailable` when the
  MarketAux call fails.
- **Redis caching (`app/cache.py`)** with TTLs from `config.py`: quotes 60s
  (`quote_cache_ttl`), news 15min (`news_cache_ttl`), FX 1hr (`fx_cache_ttl`),
  indicators 15min (`indicators_cache_ttl`).
- **Scheduler leader** (`tasks/leader.py`): only one process runs jobs. It holds the
  Postgres advisory lock `7400418` on a dedicated connection and pings it every 30 s,
  starting the scheduler on acquire and stopping it on loss. Failover bounds: the leader
  demotes within about 50 s of losing its connection (30 s interval + 2 x 10 s call
  timeout, `tcp_user_timeout` 20 s) and the server frees the lock at about 60 s (session
  keepalives), so the old leader always stops first. In-flight jobs can outlive demotion;
  idempotency (the EOD unique index, `SKIP LOCKED` on notifications) covers it.
  Non-Postgres URLs use an always-leader lock. Lock key registry (identical across the
  platform, never reuse): `7400417` Navigator init/migrate, `7400418` Navigator scheduler
  leader, `7400419` and `7400420` trender (see `app/locks.py`).
- **APScheduler jobs** (`tasks/scheduler.py`, `build_scheduler()`; defaults `coalesce`,
  `max_instances=1`, `misfire_grace_time=120`; every job is wrapped by a heartbeat that
  writes `job_heartbeats` and is skipped when this process is not the leader):

  | Job id (= heartbeat name) | Trigger | What it does |
  |---|---|---|
  | `scheduler_leader` | every 30 s (leader loop, not a job) | leader heartbeat |
  | `quote_refresh` | every 15 min (`QUOTE_REFRESH_INTERVAL_MINUTES`) | quotes for held/alerted assets whose exchange is in session; writes the price snapshots that prove freshness |
  | `price_alert_evaluation` | every 15 min (`ALERT_EVALUATION_INTERVAL_MINUTES`) | evaluates active alerts; sends Telegram notifications |
  | `eod_snapshot` | 16:30 America/New_York, daily | EOD close per held asset; today's portfolio row only when every held, priceable, in-session asset has today's row (refreshes `fx_daily_rates` first) |
  | `breadth_snapshot` | 17:00 America/New_York, daily | S5FI/S5TH into Redis (no expiry). Constituents from Wikipedia, or the bundled `app/data/sp500_constituents.txt` on any source error. Needs closes for at least 90% of constituents overall and on each of the last two days (dates below 90% coverage are dropped), and 90% valid members per figure; otherwise the job fails, nothing is cached and the old value stays |
  | `eod_catchup` | 17:15 America/New_York, daily, and from `leader_startup` | fills missed EOD days from Yahoo daily bars, never overwriting (window: last row - 5 d, at least 30 d back, 183 d for new holdings; `connectors.NotFound` is "no data", not a failure; any other source error, including a cool-down, fails that asset); then refreshes `fx_daily_rates` and writes portfolio rows (skipped while `portfolio_snapshots` is empty), and earlier missing portfolio days insert-only |
  | `movers_refresh` | every 15 min (`MOVERS_REFRESH_INTERVAL_MINUTES`) | pre-warms the US and IL movers caches; fails, naming each failed region, if a region's scan wrote nothing (a failed scan never replaces the fresh or stale copy) |
  | `missed_daily_slots` | every 15 min (no heartbeat of its own; `misfire_grace_time=None`, so it runs once, late, on wake) | host-sleep catch-up: when the US session is closed and a daily slot, weekends included (`eod_snapshot` 16:30, `breadth_snapshot` 17:00, `eod_catchup` 17:15 New York) is over 1 h past with no `last_started_at` since it, runs that job under its own heartbeat, in the order `eod_snapshot` (`only_closed`), `eod_catchup`, `breadth_snapshot`; a failed run is not retried; leader only |
  | `leader_startup` | once, 15 s after becoming leader | runs `eod_snapshot` (only if the US session is closed and its latest 16:30 slot was missed; writes only exchanges that are already closed), `eod_catchup`, `backfill_daily_snapshots_job` (refreshes `fx_daily_rates`; once, guarded by the `fx_history_rebuild` marker and only when every held currency has rate coverage, rebuilds `portfolio_snapshots` at each day's FX rate; otherwise fills it only if empty), `breadth_warm_start` in order |

  `backfill_historical` no longer exists: `eod_catchup` and `leader_startup` replace it.
- **EOD rules** (`services/eod.py`, `services/sessions.py`): EOD eligibility is separate
  from alertability. An EOD row needs only a price, a usable timestamp and no error/stale/
  `db_cache` (a fund or a Polygon/Finnhub bar still counts), while `is_alertable` also needs
  a live source and a fresh market time. There is one EOD row per asset per trade day
  (partial unique index `uq_price_snapshots_eod` on `(asset_id, trade_date)`); reruns keep
  the earlier timestamp. `eod_backfill` rows are stamped at the session close (crypto 23:59:59
  UTC; `eod_catchup` rows for other venues at 12:00 UTC on the trade date, capped at now).
  Funds (no live source) report `not_monitored` and are never alertable. Holidays are
  not modelled; `old_market_time` is what they look like. `old_market_time` and `not_monitored`
  are neutral (logged at INFO, outside the failure rule). Known gap: a feed that returns a
  frozen `regularMarketTime` yields `old_market_time` (neutral) and pauses alerts silently;
  the freshness check does not catch it.
- **Health** (`routers/health.py`, `services/health.py`): `GET /health` is shallow
  liveness (no DB). `GET /health/deep` returns `{"status": "ok|degraded|down", "checks":
  {name: {"ok", "detail"}}}` covering db, migrations, scheduler leader, each job heartbeat,
  alert delivery and price freshness for US/TASE/crypto. HTTP 200 for ok/degraded, 503 for
  down (a critical check failed). Details are counts and ages only: no secrets, symbols or
  quantities. It also returns a top-level `sources` section (per stored source: state,
  last success time, last failure class and time, consecutive failures, cool-down end;
  never `last_error`) and a `source_<name>` check for each. The check fails only while the
  source is `cooling_down` (breaker open); a `down` source (failures below the breaker
  threshold, still being called) stays ok, its detail saying `down, N failure(s), ...`.
  Non-critical unless the name is in `CRITICAL_SOURCES` (then a cooling-down source makes
  the status `down`). Names: `yahoo`,
  `coingecko`, `polygon`, `finnhub`, `alphavantage`, `cnn_fear_greed`, `alternative_me`,
  `exchangerate`, `marketaux`, `wikipedia`.
- **Market indicators** are wired end to end: `GET /api/markets/indicators?keys=` ->
  `routers/markets.py` -> `services/indicators.py` (`IndicatorsService`) -> providers
  (`cnn.py`, `alternative_me.py`, Yahoo). The service does no unit scaling (the connector
  does it) and never caches a sentiment reading whose `value` is None. Design doc:
  `docs/superpowers/specs/2026-07-23-market-indicators-design.md`. Breadth (S5FI/S5TH) is
  computed by the `breadth_snapshot` job into Redis. A failing indicator returns
  `value: null` plus `error`, never a 500.
- **Migrations**: new revisions go in `backend/alembic/versions/` with readable ids
  (`0007`, ...; `0005` adds `source_status`, `0006` writes the `yield_scale_cutover` marker). `python -m app.migrate` runs under advisory lock `7400417`: empty schema ->
  `upgrade head`; legacy schema (tables but no `alembic_version`, i.e. old local DBs) ->
  converge, verify, stamp `0001`, upgrade; it refuses and stamps nothing if verification
  fails. The legacy-adopt path is for local/dev DBs only (production starts fresh at head).
  Adding a value to a Postgres enum needs `op.get_context().autocommit_block()` around
  `ALTER TYPE ... ADD VALUE`.
- **Deploy**: Navigator sits behind the shared edge Caddy (zivalx-ops), which owns TLS and
  basic auth. Navigator has neither; only `navigator-nginx` joins the external `edge`
  network. `scripts/deploy.sh` takes a pre-deploy dump first (skipped on a first deploy).

## Tests

Backend: run `pytest -q` from `backend/` (SQLite, no services needed). Postgres tests are
opt-in and skipped unless `TEST_POSTGRES_URL` is set: `test_pg_migrations.py`,
`test_pg_leader.py`, `test_pg_notify.py`, `test_enum_migration.py`. Each test gets its own
scratch schema.

Tests never reach the network. To fake HTTP use the `web` fixture (`tests/fake_web.py`):
`web.route(host, path, json=...)`, answered at `httpx.AsyncClient.send`. An autouse guard
in `conftest.py` resets the connectors breaker/pacer registry, makes connector sleeps
instant, blocks real transports and `yfinance.download`, and fails any test that tried the
network or made an unrouted `web` request, even if the code under test swallowed the
error. It records scheme, host and path only (never a query string).

Use a throwaway container with a free port and remove it afterwards:
```bash
docker run -d --name nav-test-pg -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:15
TEST_POSTGRES_URL=postgresql://postgres:test@localhost:55432/postgres \
  .venv/bin/python -m pytest -q tests/test_pg_*.py tests/test_enum_migration.py
docker rm -f nav-test-pg
```
No frontend test setup was found.

## Gotchas

- **Daily FX history** lives in `fx_daily_rates` (units of CCY per USD, bar date in the exchange timezone, Europe/London),
  refreshed at startup and in the EOD job. Stored `portfolio_snapshots` rows use strict
  historical rates and skip a day with no rate (never today's); live views fall back to
  today's rate with a warning. The live rate (`FxService.get_rate`) comes from the same Yahoo
  `{CCY}=X` quote (`regularMarketPrice`), then ExchangeRate-API, then the latest `fx_rates` row. Lot cost uses the purchase-date rate. The `fx_history_rebuild`
  marker records the one-time rebuild of the stored series.
- **Yahoo yield tickers are in percent**: `connectors.yahoo` scales `^TNX` (US 10Y) and
  `^TYX` (US 30Y) by 0.1, so quotes are in percent everywhere, including watchlists and
  alerts. Revision `0006` writes the `yield_scale_cutover` marker; price alerts on these
  symbols created before it are paused until the conversion writes
  `yield_alerts_converted`. Deploy order: deploy (0006 runs, yield alerts pause) ->
  `docker compose exec api python -m scripts.convert_yield_alerts` (dry run, symbols and
  counts only) -> `--apply` (alert and watch-target prices x0.1 once; a second run is a
  no-op; exits 1 without the cutover marker). It never touches lots or price snapshots:
  EOD rows stored for these symbols before the change stay ×10.
- **Yahoo minor units are normalized to major units** (ILA agorot, GBp/GBX pence, ZAc)
  by the connector at every Yahoo entry point (breadth's bulk closes are unscaled, which
  does not matter for a price-vs-average comparison). Quotes carry `unitFactor`; the quote cache key is `quote:v2:{SYMBOL}` (v2 so
  pre-normalization entries are ignored). Never price non-USD assets with USD-only fallbacks.
- **Enum values**: the currencies (ILS HKD CNY KRW TWD SGD INR SEK DKK NOK AUD CAD ZAR)
  and region IL are part of the `0001` baseline (legacy DBs get them from the frozen
  converge in `app/legacy_schema.py`). The `minor_units_cutover` marker in
  `maintenance_runs` is written by the baseline on fresh DBs and by the converge on legacy ones.
- **Cutover marker and paused alerts**: price alerts on minor-unit listings (or on stale
  quotes) created before the cutover are paused until the audit script's `--apply`
  writes `minor_unit_alerts_converted`. Holdings that can't be valued are flagged
  `valueUnavailable` + `unavailableReason` (fx_unavailable | lot_currency_check |
  price_unavailable) and excluded from totals; the EOD snapshot is skipped if a rate is missing.
- **Audit script + deploy order**: `docker compose exec api python -m scripts.audit_asset_currencies`
  is a dry run (prints symbols/codes/counts only); `--apply` fixes asset
  currency/region/exchange and converts pre-cutover alert/watch-target prices x0.01 once.
  It never changes lots. `--apply` exits 0 once its writes are committed and the
  conversion marker is written (or already present), even if some listings were skipped
  (they are listed as `skipped (not verified, not changed): ...`); it exits 1 and writes
  nothing if Yahoo was unreachable or a skipped listing still has legacy price rows, and
  exits 1 if there is no cutover marker (nothing could be converted).
  Deploy Navigator first -> audit dry run -> `--apply` -> then trender.
  Don't edit price alerts or watchlist targets between deploy and `--apply`; pre-cutover
  rows are converted ×0.01 by creation time.
  `POST /assets/` for stock/etf/fund derives currency/exchange/region from Yahoo (503 if
  unreachable, 422 unsupported currency). Spec: `docs/superpowers/specs/2026-11-17-tase-ils-support-design.md`.
- **Company links** (`services/company_links.py`, tables `companies`, `company_listings`,
  `company_link_exclusions`): stock listings with the same exact Yahoo long name (TEVA /
  TEVA.TA) are grouped, best-effort, in a background task after `POST /api/assets/`. Unlink
  (`DELETE /api/companies/{id}/listings/{symbol}`) is remembered in the exclusions table.
  Backfill order after deploy (0004 runs automatically): `docker compose exec api python -m
  scripts.link_companies` (dry run, prints symbols and company names only), then `--apply`;
  `POST /api/companies/relink` does the same from the app. The export's optional `company`
  field comes from these tables. Spec: `docs/superpowers/specs/2026-11-26-company-listings-design.md`.
- Ports: backend 7000, frontend dev 7070 (not the 8000/5173 in the older docs).
- Schema changes: add a revision under `backend/alembic/versions/` (see Migrations
  above); editing a model alone changes nothing on Postgres. SQLite tests still use
  `create_all()`.
- `/health/deep` returns 503 only when a critical check is down; the ops watchdog polls it.
  TASE close times in `services/sessions.py` (`_TASE_DAYS`) are unverified constants taken
  from the design spec; check them against tase.co.il before relying on them.
- Prod containers: `navigator-postgres`, `navigator-redis`, `navigator-api`,
  `navigator-frontend`, `navigator-nginx`. Basic auth used to be in Navigator's nginx; it now
  lives at the edge Caddy (zivalx-ops), and nginx has no `auth_basic`.
- `seed.py` populates sample assets/holdings (run `python -m app.migrate` first); `seed_watchlists.py` separately seeds
  categorized watchlists (Energy, Metals, etc.) by calling the running API at
  `http://localhost:7000/api` — run it after the API is up, not standalone.
