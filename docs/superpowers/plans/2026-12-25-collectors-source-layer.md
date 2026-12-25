# Navigator on the shared `collectors` source layer — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every inbound read Navigator makes from an outside data source goes through the `connectors` library (tag v0.2.0), with persisted breaker state, a `sources` health section, and completeness gates so partial or failed data is never stored or reported as success.

**Architecture:** `app/providers/*.py` stay as Navigator's *thin adapters*: same class and method names the services already call, but each one wraps a `connectors` client and maps its typed records to Navigator's dicts. No HTTP code is left in Navigator except outbound Telegram (out of scope). Fallback order, caching and DB fallback stay in the services. Breaker state is persisted in a new `source_status` table through a `StatusStore` set with `connectors.configure()` at startup.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2 (sync sessions), Alembic, Redis cache, APScheduler, pytest + pytest-asyncio, `connectors` 0.2.0 (`SourceClient`, `expect`, `SourceStatus`, per-source connectors).

**Spec:** `git -C /Users/ziv.a/repos_/collectors/collectors show v0.2.0:docs/superpowers/specs/2026-12-24-shared-source-layer-design.md` (sections "Boundary" and "How the apps use it" are binding). Library behaviour: README "Source guard" and CHANGELOG `[0.2.0]` at the same tag. A copy of the tag is extracted at `/private/tmp/claude-502/s/522823605800/scratchpad/coll` (read `src/connectors/<name>/client.py` for exact behaviour).

## Global Constraints

- Work only in `/Users/ziv.a/repos_/_wt/navigator-collectors` (branch `feat/collectors-source-layer`). Never touch `/Users/ziv.a/repos_/navigator`, `/Users/ziv.a/repos_/_local-stack`, running containers, or `:latest`/`:local` images.
- Never read, cat or grep `.env*` files (use `backend/.env.example` for names), `~/.config`, `*.session` or cookie files.
- Tests: `cd backend && .venv/bin/python -m pytest -q` (SQLite, no live network, never localhost:5432). Baseline before this plan: **590 passed, 20 skipped**. Every task ends green.
- Dependency line, verbatim, in `backend/requirements.txt`: `connectors[yahoo-bulk] @ https://github.com/zivalx/collectors/archive/refs/tags/v0.2.0.tar.gz`
- Import names from `connectors` (top-level exports) or `connectors.<source>`; the one private import allowed is `connectors.common.guard.reset_registry` in `tests/conftest.py`.
- Out of scope (do not move): LLM calls, outbound Telegram (`app/providers/telegram.py`), the export API, the provider fallback order.
- Navigator's provider order stays: crypto CoinGecko → Yahoo `<SYM>-USD` → DB; stock/ETF/index Yahoo → Polygon → Finnhub (USD-listed only) → DB; US movers Alpha Vantage → Polygon → Yahoo curated list; IL movers Yahoo only; live FX Yahoo `{CCY}=X` → ExchangeRate-API → `fx_rates` row.
- Connector errors are `connectors.SourceError` subclasses. Adapters let them propagate (never turn them into `ValueError`, never return a price of 0).
- Commits: conventional message, then a blank line and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit only files you changed. No push.
- Docker builds only as `navigator-api:collectors-test`, with `DOCKER_BUILDKIT=1 docker build --secret id=corp_ca,src=/Users/ziv.a/certs/sfw-esh-root-ca.pem -f backend/Dockerfile.prod backend`. A 403 "Blocked by Security Policy" means stop and report.

## Review Focus

1. **Breaker and pacer state leaking between tests** (the registry is process-global): a test that trips the `yahoo` breaker must not make a later test fail with `SourceCoolingDown`. Pinned by the autouse reset in Task 1 (`test_breaker_state_does_not_leak_*`).
2. **Yahoo cooling down while a quote is requested**: `SourceCoolingDown` must fall through to Polygon/Finnhub and then the DB snapshot, never a 500. Pinned in Task 6 (`test_yahoo_cooling_down_falls_back_to_db`).
3. **Status store outage** (DB unreachable when the breaker saves): source calls must still succeed. Pinned in Task 3 (`test_store_failure_does_not_fail_source_call`).
4. **Movers refresh fails while a fresh 30-min copy still exists**: the job must report failure (today it probes the cache and says success). Pinned in Task 7 (`test_refresh_reports_failure_even_with_fresh_copy`).
5. **Wikipedia short or failing** (connector raises `Incomplete` under 450 rows, or `Blocked`): breadth uses the bundled list and still applies the 90% gate. Pinned in Task 10 (`test_constituents_fall_back_to_bundled_list`).

---

### Task 1: Dependency pin and network-free test harness

**Files:**
- Modify: `backend/requirements.txt`
- Modify: `backend/tests/conftest.py`
- Create: `backend/tests/fake_web.py`
- Test: `backend/tests/test_test_harness.py`

**Interfaces:**
- Produces: autouse fixture `_source_guard_isolation` (resets `connectors` registry before each test, makes `SourceClient` sleep instant, blocks real sockets and `yfinance.download`, fails the test at teardown if a live call was attempted).
- Produces: fixture `web` → `FakeWeb` with `web.route(host: str, path: str, *, json=None, text=None, status=200, handler=None)` (handler: `Callable[[httpx.Request], httpx.Response]`; path matches exactly, or as a prefix when it ends with `*`), `web.calls: list[httpx.Request]`. It patches `httpx.AsyncClient.send` at class level, so it serves the old providers and `SourceClient` alike. An unrouted request raises `RuntimeError("unrouted request: <host><path>")`.

- [ ] **Step 1: Add the dependency.** Add the verbatim `connectors[...] @ ...tar.gz` line under `# HTTP client`. Keep `yfinance==0.2.66` and `pandas` pinned (the extra needs yfinance>=0.2.66). Remove nothing yet.
- [ ] **Step 2: Write `tests/test_test_harness.py`:**
  - `test_live_network_is_blocked`: an `httpx.AsyncClient().get("https://example.com")` inside the test raises; the guard records it (assert via the fixture's recorded list, then clear it so teardown passes).
  - `test_web_routes_requests`: `web.route("query1.finance.yahoo.com", "/v8/finance/chart/*", json={"ok": 1})`; a `connectors.SourceClient("yahoo").get_json(...)` returns `{"ok": 1}` and `len(web.calls) == 1`.
  - `test_breaker_state_does_not_leak_part1` / `_part2`: part1 opens the `yahoo` breaker (route a 503 and call `YahooClient().get_quote("AAPL")` until `SourceCoolingDown`); part2 (runs after) routes a valid chart and `get_quote` succeeds.
  - `test_retries_do_not_sleep`: a 503 route served 3 times completes in under 1 s.
- [ ] **Step 3: Run** `.venv/bin/python -m pytest -q tests/test_test_harness.py` → FAIL (fixtures missing).
- [ ] **Step 4: Implement** `tests/fake_web.py` and the autouse fixture in `conftest.py`. Instant sleep: wrap `connectors.SourceClient.__init__` so `sleep` defaults to an async no-op. Block sockets by patching `httpx.AsyncHTTPTransport.handle_async_request` and `httpx.HTTPTransport.handle_request` to record and raise `RuntimeError("live network in tests")`; patch `yfinance.download` the same way. Reset with `connectors.common.guard.reset_registry()`.
- [ ] **Step 5: Run the full suite.** Expected: 590+new passed. Any existing test that now fails because it reached the network is fixed by routing it through `web` or a monkeypatch (do not loosen the guard). List such tests in the commit body.
- [ ] **Step 6: Commit** `test: network-free harness and connectors 0.2.0 dependency`.

### Task 2: Pin today's provider outputs (written against the OLD code)

These tests describe what Navigator returns today, through `web`, so they keep passing after the swap. Where a later task changes behaviour on purpose, that task edits the named assertion and says so. Use fixture payloads with 2-decimal raw values so rounding is identical before and after.

**Files:**
- Create: `backend/tests/test_provider_outputs.py`
- Create: `backend/tests/fixtures/yahoo_chart_*.json` as needed (or build payloads in Python helpers inside the test file)

**Interfaces:**
- Consumes: `web` (Task 1).
- Produces: pinned behaviour of `YahooFinanceProvider`, `CoinGeckoProvider`, `PolygonProvider`, `FinnhubProvider`, `AlphaVantageProvider`, `CNNFearGreedProvider`, `AlternativeMeFearGreedProvider` public methods.

- [ ] **Step 1: Write the tests** (each constructs the provider with no arguments or with `api_key="k"`, and closes it):
  - `test_yahoo_quote_usd`: chart meta `{currency: "USD", regularMarketPrice: 190.5, chartPreviousClose: 188.0, regularMarketTime: 1766000000, exchangeTimezoneName: "America/New_York", fullExchangeName: "NasdaqGS"}` → dict with `symbol "AAPL"`, `price 190.5`, `change 2.5`, `changePercent 1.33`, `currency "USD"`, `unitFactor 1.0`, `exchange "NasdaqGS"`, `exchangeTimezone "America/New_York"`, `marketTime` = ISO of that epoch in UTC, `source "yahoo"`, and a `timestamp` ISO string.
  - `test_yahoo_quote_agorot`: `currency "ILA"`, price 1234.0, previous 1200.0 → `price 12.34`, `change 0.34`, `changePercent 2.83`, `currency "ILS"`, `unitFactor 0.01`.
  - `test_yahoo_quote_blank_currency_is_usd`: `currency ""` → `currency "USD"`.
  - `test_yahoo_quote_tnx_unscaled_today`: `^TNX` price 42.5 → `price 42.5` (Task 4 changes this to 4.25 on purpose).
  - `test_yahoo_chart_meta`: returns `{"currency","unitFactor","exchangeName","fullExchangeName","instrumentType","longName"}`; a 404 → `None`.
  - `test_yahoo_historical_changes`: 30 closes 100..129 and `regularMarketPrice 130` → `{"change_1d": round((130-128)/128*100,2), "change_1m": ..., "change_6m": 30.0}`.
  - `test_yahoo_fx_quote_and_history`: `ILS=X` meta price 3.6 → `3.6`; history bars (Europe/London tz) → list of `(date, rate)` with summer-time dating in London.
  - `test_yahoo_search_filters_types` and `test_yahoo_search_listings_raw`: one EQUITY, one ETF, one OPTION hit → `search` keeps two with `asset_type` stock/etf and `name` = shortname or longname; `search_listings` keeps all three with `quote_type` upper-cased.
  - `test_coingecko_quote`: `{"bitcoin": {"usd": 50000, "usd_24h_change": 2.0, "usd_24h_vol": 1e9}}` → `price 50000`, `change 1000.0`, `changePercent 2.0`, `currency "USD"`, `volume24h 1e9`, `symbol "BTC"`.
  - `test_polygon_quote_and_movers`: prev agg `{c: 110, o: 100, h, l, v, t}` → `change 10.0`, `changePercent 10.0`, `timestamp` = datetime of `t`; movers → rows with `name ""`, `source "polygon"`, rounded fields.
  - `test_finnhub_quote`: `{c: 10, d: 0.5, dp: 5.26, h, l, o, pc, t}` → mapped dict incl. `previousClose`.
  - `test_alphavantage_movers`: `top_gainers`/`top_losers` items → `{symbol, name "", price, change, changePercent (from "5.2%"), volume int, source "alphavantage"}`.
  - `test_cnn_and_alternative_me`: CNN `{fear_and_greed: {score: 55.123, rating: "Greed", previous_close: 50.0}}` → `{"value": 55.12, "rating": "greed", "change": 5.12}`; alternative.me two entries `"60"`,`"55"` "Extreme Greed" → `{"value": 60.0, "rating": "extreme_greed", "change": 5.0}`.
- [ ] **Step 2: Run** `pytest -q tests/test_provider_outputs.py` → PASS against today's code (these are pins; a failure means the fixture is wrong, not the code).
- [ ] **Step 3: Commit** `test: pin provider outputs before the connectors swap`.

### Task 3: `source_status` table, DB-backed StatusStore, `sources` in `/health/deep`

**Files:**
- Create: `backend/alembic/versions/0005_source_status.py` (revision `'0005'`, down `'0004'`)
- Create: `backend/app/models/source_status.py`; register in `app/models/__init__.py` and in the model import line of `tests/conftest.py`
- Create: `backend/app/source_store.py`
- Modify: `backend/app/main.py` (lifespan), `backend/app/config.py`, `backend/.env.example`, `backend/app/services/health.py`, `backend/app/routers/health.py`, `backend/app/logging_config.py`
- Test: `backend/tests/test_source_store.py`, `backend/tests/test_health.py`

**Interfaces:**
- Produces: `SourceStatusRow` (table `source_status`): `source` String PK; `state` String not null default `'ok'`; `last_success_at`, `last_failure_at`, `cooldown_until` DateTime(timezone=True) nullable; `last_failure_class` String nullable; `last_error` Text nullable; `consecutive_failures` Integer not null default 0; `updated_at` DateTime(timezone=True) server default `now()`.
- Produces: `class DbStatusStore(session_factory=SessionLocal)` implementing `connectors.StatusStore`: `async load(source) -> SourceStatus | None`, `async save(status) -> None` (dialect upsert via `app.db_upsert.insert_for`, `on_conflict_do_update` on `source`), `async load_all() -> list[SourceStatus]`. Each runs its DB work in `asyncio.to_thread` with a fresh session that is always closed.
- Produces: `configure_sources() -> None` in `app/source_store.py` = `connectors.configure(store=DbStatusStore())`; called in `lifespan` right after `init_db()`.
- Produces: `settings.critical_sources: str = ""` (env `CRITICAL_SOURCES`, comma-separated source names) and property `critical_sources_set -> set[str]`; `settings.yahoo_requests_per_second: float = Field(8.0, gt=0)` (used in Task 4).
- Produces: `health.load_source_statuses(db, now) -> list[SourceStatus]` (rows → `SourceStatus.from_dict(...)`, `.refreshed(now)`, sorted by source); `deep_checks` appends a `source_<name>` `Check` per stored source with `critical = name in settings.critical_sources_set`, `ok = state == "ok"`; detail is one of `"ok, last success <age> ago"` / `"ok, no success yet"` / `"cooling down, <age> left after <FailureClass>"` / `"down, <n> failure(s), last <FailureClass> <age> ago"` (use `_age`). Never include `last_error`.
- Produces: `/health/deep` body gains `"sources": {name: {"state", "last_success_at", "last_failure_class", "last_failure_at", "consecutive_failures", "cooldown_until"}}` (ISO strings or null), `{}` when the read fails.

- [ ] **Step 1: Write failing tests** in `tests/test_source_store.py` (use a SQLite sessionmaker like `db_session`'s):
  - `test_save_then_load_roundtrip`: save a `SourceStatus(source="yahoo", consecutive_failures=3, last_failure_class="SourceDown", last_failure_at=aware, cooldown_until=aware)`, load → equal fields (aware UTC datetimes).
  - `test_save_upserts`: two saves for `yahoo` → one row with the second values.
  - `test_load_all_and_missing`: `load("nope") is None`; `load_all()` returns every row.
  - `test_breaker_state_survives_restart`: `connectors.configure(store=store, policy=BreakerPolicy(failure_threshold=1))`, a routed 503 makes a `SourceClient("yahoo")` call fail and open the breaker; `reset_registry()` then `configure(store=store)` again (a "restart"); the next call raises `SourceCoolingDown` with `len(web.calls)` unchanged.
  - `test_store_failure_does_not_fail_source_call`: a store whose session factory raises; configure it; a routed 200 call succeeds.
- [ ] **Step 2: Write failing tests** in `tests/test_health.py`: `test_sources_section_lists_rows` (insert two rows; body `sources` has both, no `last_error` key), `test_failing_source_is_degraded_not_down` (a `down` row, no critical sources → status `degraded`, HTTP 200), `test_critical_source_failure_is_down` (`settings.critical_sources="yahoo"` → 503), `test_cooling_down_detail` (detail starts with `"cooling down,"`, no URL or error text in it).
- [ ] **Step 3: Run** both files → FAIL.
- [ ] **Step 4: Implement** model, migration (mirror the model exactly; follow `0004`'s style), store, settings (+ `.env.example` lines `CRITICAL_SOURCES=` and `YAHOO_REQUESTS_PER_SECOND=8`), lifespan call, health changes. Add `"connectors.common.source_client"` to `_NOISY` in `logging_config.py` (its per-request INFO lines would flood the log; warnings still show).
- [ ] **Step 5: Run** the two files, then the full suite (incl. any migration/metadata parity test) → PASS.
- [ ] **Step 6: Commit** `feat: source_status table, DB StatusStore and sources in /health/deep`.

### Task 4: Yahoo adapter over `connectors.yahoo`

**Files:**
- Modify: `backend/app/providers/yahoo.py` (rewrite internals; delete all `httpx`, URLs, headers, payload walking)
- Modify: `backend/app/services/asset_identity.py`, `backend/app/services/company_links.py` (only exception types if needed), `backend/scripts/audit_asset_currencies.py`
- Modify tests that injected `provider.client = httpx.AsyncClient(transport=MockTransport)` or patched `httpx.AsyncClient.get`: `test_yahoo_normalization.py`, `test_fx_live.py`, `test_audit_asset_currencies.py`, `test_asset_identity.py`, `test_company_links.py`, `test_il_markets.py` — convert to `web` routes (keep every assertion's meaning)
- Test: `backend/tests/test_provider_outputs.py` (edit the `^TNX` pin), `backend/tests/test_yahoo_adapter.py`

**Interfaces:**
- Consumes: `settings.yahoo_requests_per_second`, `settings.yahoo_max_concurrency` (Task 3).
- Produces: `YahooFinanceProvider(client: connectors.yahoo.YahooClient | None = None)`; default client is `YahooClient(YahooClientConfig(requests_per_second=settings.yahoo_requests_per_second, max_concurrency=settings.yahoo_max_concurrency))`; `close()` closes it only if owned. Keeps `MOVER_TICKERS`, `IL_MOVER_NAMES`, `supports_symbol`.
- Produces (same names and dict shapes as Task 2 pins): `get_quote(symbol) -> dict`, `get_quotes(symbols) -> dict[str, dict]` (keeps its own semaphore loop over `self.get_quote` so monkeypatched `get_quote` still drives it; failed symbols skipped), `get_chart_meta(symbol) -> dict | None` (`NotFound` → `None`), `get_historical_changes(symbol) -> dict` (`NotFound` → `{}`), `get_fx_quote(currency) -> float`, `get_fx_history(currency, start, end) -> list[tuple[date, float]]`, `search(query, limit) -> list[dict]`, `search_listings(query, limit) -> list[dict]`, plus the movers methods (unchanged here; Task 7 changes them).
- Produces (new, for later tasks): `get_daily_bars(symbol: str, start: date) -> connectors.yahoo.Chart` (`YahooClient.get_chart(symbol, start=start)`), `download_closes(symbols: list[str]) -> connectors.yahoo.BulkCloses` (`connectors.yahoo.download_closes(symbols, period="1y", chunk_size=100)`).

Quote mapping from `connectors.yahoo.Quote q` (factor = `q.unit_factor * q.value_scale`): `price q.price`; `change` = 0 if `q.change is None`, else `round(q.change, 2)` when factor == 1 else `round(q.change, 6)`; `changePercent` = 0 if `q.change_percent is None` else `round(q.change_percent, 2)` (0 when the previous close is missing is today's behaviour, kept); `currency q.currency or "USD"`; `unitFactor q.unit_factor`; `exchange q.exchange or ""`; `exchangeTimezone q.exchange_tz`; `marketTime q.market_time.isoformat()` or None; `timestamp` now (UTC ISO); `source "yahoo"`; `symbol` upper-cased input.

- [ ] **Step 1: Edit the `^TNX` pin** in `test_provider_outputs.py` to `price == 4.25` and rename it `test_yahoo_quote_tnx_scaled_by_connector` (intended change: the connector applies ×0.1).
- [ ] **Step 2: Write failing tests** in `tests/test_yahoo_adapter.py`:
  - `test_quote_without_price_raises_not_zero`: meta without `regularMarketPrice` and no bar closes → `pytest.raises(connectors.BadData)`.
  - `test_quote_without_price_uses_last_close`: no `regularMarketPrice`, bar closes `[10.0, 11.0]` → `price 11.0` (connector behaviour).
  - `test_chart_error_body_is_none_for_meta`: 404 with `{"chart": {"error": {...}}}` → `get_chart_meta` returns None; a 503 → raises `connectors.SourceDown`.
  - `test_get_daily_bars_returns_major_units`: ILA bars → `chart.bars[i].close` ×0.01.
  - `test_injected_client_not_closed`: provider given a client does not close it.
- [ ] **Step 3: Run** → FAIL.
- [ ] **Step 4: Implement** the adapter. In `asset_identity.derive_listing` and `scripts/audit_asset_currencies.py`, catch `connectors.SourceError` where they caught `(httpx.HTTPError, ValueError)` (same messages/exit paths; the audit line becomes `skipped (yahoo unreachable: <ClassName>)`). Remove their `httpx` imports.
- [ ] **Step 5: Run** the full suite → PASS (Task 2 pins unchanged except the `^TNX` one).
- [ ] **Step 6: Commit** `feat: Yahoo provider is a thin adapter over connectors.yahoo`.

### Task 5: EOD catch-up reads daily bars through the adapter

**Files:**
- Modify: `backend/app/tasks/scheduler.py` (`_catchup_asset`, `eod_catchup`; delete `YAHOO_CHART_URL`, `YAHOO_HEADERS`, the `httpx` import and the `normalize_quote_currency` import)
- Delete: `backend/app/services/currency_units.py` and `backend/tests/test_currency_units.py` if nothing else imports them (the connector owns minor units now); otherwise keep and say why in the commit
- Modify: `backend/tests/test_eod_catchup.py` (switch HTTP fakes to `web` or to a fake `get_daily_bars`)

**Interfaces:**
- Consumes: `YahooFinanceProvider.get_daily_bars(symbol, start) -> Chart` (Task 4).
- Produces: `_catchup_asset(db, provider: YahooFinanceProvider, asset, now) -> int | None` (replaces the `client` parameter); `eod_catchup` creates one provider and closes it in `finally`.

Rules: Yahoo symbol as today (crypto `<SYM>-USD`); `start` = `_catchup_start(...).date()`; skip bars with `bar.date < start`; `connectors.NotFound` → return None ("no data"); any other `SourceError` propagates (counted as a failed asset, as today). Bar zone = `ZoneInfo("UTC")` for crypto, else `ZoneInfo(chart.meta.exchange_tz)` (connector falls back to UTC); `trade_date = bar.date`; `price = bar.close` (already major units); `currency = chart.meta.currency or "USD"`. For exchange `"other"`, the row time is `datetime.combine(bar.date, time(0), zone)` in UTC (the connector does not expose raw bar timestamps; intended change).

- [ ] **Step 1: Update** `test_catchup_crypto_and_other_rules` line asserting the "other" timestamp to the midnight-in-zone rule, and add `test_catchup_agorot_bars_stored_in_ils` (ILA chart → stored `price` ×0.01, currency ILS) and `test_catchup_cooling_down_counts_as_failure` (open the `yahoo` breaker first → job raises `RuntimeError("EOD catch-up: 1 asset(s) failed...")`, nothing written for that asset).
- [ ] **Step 2: Run** `pytest -q tests/test_eod_catchup.py` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite → PASS.
- [ ] **Step 5: Commit** `feat: EOD catch-up uses connectors daily bars`.

### Task 6: CoinGecko, Polygon, Finnhub and Alpha Vantage adapters; quote fallback never prices 0

**Files:**
- Modify: `backend/app/providers/coingecko.py`, `polygon.py`, `finnhub.py`, `alphavantage.py`, `__init__.py`
- Delete: `backend/app/providers/base.py` (and `BaseProvider` from `__init__`)
- Modify: `backend/app/services/market_data.py` (only where needed)
- Modify: `backend/tests/test_market_data_fallback.py` and any test importing `BaseProvider`
- Test: `backend/tests/test_provider_outputs.py` (must stay green), `backend/tests/test_market_data_fallback.py`

**Interfaces:**
- Produces: `CoinGeckoProvider(client=None)` with `get_quote(symbol) -> dict`, `supports_symbol(symbol, asset_type)` (crypto and symbol in `connectors.coingecko` `COIN_IDS`), `close()`.
- Produces: `PolygonProvider(api_key, client=None)` with `get_quote(symbol)` (via `get_previous_close`) and `get_movers(direction, limit) -> list[dict]`; `FinnhubProvider(api_key, client=None).get_quote(symbol)`; `AlphaVantageProvider(api_key, client=None).get_all_movers() -> {"gainers": [...], "losers": [...]}`. Keep only methods that have callers (grep `app/` and `scripts/`); delete the rest.
- Each adapter raises `connectors.BadData` when the mapped price is missing or ≤ 0, and maps fields exactly as the Task 2 pins (old defaults: missing change → 0, Polygon/Finnhub `currency "USD"`, Polygon `change = close - open`). Polygon movers skip a ticker whose `day.close` is None or ≤ 0 (today it emits price 0).

- [ ] **Step 1: Write failing tests:**
  - `test_provider_outputs.py::test_polygon_movers_skip_missing_close` (a ticker without `day.c` is left out).
  - `test_market_data_fallback.py::test_yahoo_cooling_down_falls_back_to_db`: open the `yahoo` breaker (configure `BreakerPolicy(failure_threshold=1)`, one routed 503), no keys configured, an asset with a DB snapshot → `get_quote` returns `source "db_cache"`, `stale True`.
  - `test_market_data_fallback.py::test_zero_price_is_never_returned`: CoinGecko routes `{"bitcoin": {"usd": 0}}` and Yahoo `BTC-USD` 503 → no DB row → `pytest.raises(ValueError, match="Could not fetch quote")`; nothing cached.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite → PASS.
- [ ] **Step 5: Commit** `feat: CoinGecko, Polygon, Finnhub and Alpha Vantage adapters over connectors`.

### Task 7: Movers are honest (US and IL)

**Files:**
- Modify: `backend/app/providers/yahoo.py` (`get_us_movers`, `get_il_movers`), `backend/app/services/market_data.py` (`_fetch_and_cache_movers`, `_fetch_and_cache_il_movers`, `_refresh_movers_once`), `backend/app/tasks/scheduler.py` (`movers_refresh`)
- Test: `backend/tests/test_movers_perf.py`, `backend/tests/test_movers_honest.py`

**Interfaces:**
- Produces: `MOVERS_MIN_FRACTION = 0.75` in `providers/yahoo.py`. `get_us_movers(limit)` and `get_il_movers(limit)` call `connectors.expect(quotes, min_fraction_of=len(tickers), fraction=MOVERS_MIN_FRACTION, source="yahoo", what="movers quotes")` before sorting (raises `connectors.Incomplete`).
- Produces: `_fetch_and_cache_movers() -> bool` and `_fetch_and_cache_il_movers() -> bool` — True only when a provider's scan was written. A provider's result is written only when valid: Alpha Vantage needs both lists non-empty; Polygon fetches both directions first and needs both non-empty; a Yahoo scan that passed `expect` writes both directions (an empty IL side is legitimate). Nothing is written otherwise, so the fresh and `:stale` copies stay as they were.
- Produces: `_refresh_movers_once(region) -> bool` returns the fetch's own bool (no cache probe); `movers_refresh` raises `RuntimeError("movers_refresh: failed for US, IL")` naming every region that returned False.

- [ ] **Step 1: Write failing tests** in `tests/test_movers_honest.py` (use the `FakeCache` pattern from `test_movers_perf.py`):
  - `test_il_scan_with_no_quotes_keeps_stale_copy`: stale IL lists present, every IL quote fails → stale lists unchanged, fresh key not written, `refresh_movers("IL")` is False.
  - `test_us_scan_below_fraction_keeps_stale`: 50% of US tickers quote → nothing written, False.
  - `test_il_all_losers_is_valid`: every IL quote negative → gainers `[]` and losers written, True.
  - `test_refresh_reports_failure_even_with_fresh_copy`: fresh `movers:IL:gainers` present, scan fails → False.
  - `test_movers_job_fails_when_one_region_fails`: US ok, IL fails → `movers_refresh()` raises with `"IL"` in the message.
  - `test_polygon_one_empty_direction_falls_through`: Polygon gainers ok, losers `[]` → Yahoo scan used.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Adjust `test_movers_perf.py` only where it asserted the old "neither region" message or the cache-probe result.
- [ ] **Step 4: Run** the full suite → PASS.
- [ ] **Step 5: Commit** `fix: movers never replace the stale copy with a failed scan, and the job reports it`.

### Task 8: Live FX through the connectors

**Files:**
- Create: `backend/app/providers/exchangerate.py`
- Modify: `backend/app/services/fx.py` (delete `self.client`, the `httpx` import and both URL strings)
- Modify: `backend/tests/test_fx_live.py`

**Interfaces:**
- Produces: `ExchangeRateProvider(api_key: str | None, client=None)` with `get_rate(base: str, quote: str) -> float` (`connectors.exchangerate.ExchangeRateClient`) and `close()`.
- `FxService._fetch_exchangerate_api_rate` uses it (`api_key=settings.exchangerate_api_key or None`), keeping the "no ExchangeRate API key, using free tier" warning. `FxService.close()` closes it if created.

- [ ] **Step 1: Write failing tests** in `test_fx_live.py`: `test_keyed_quota_error_falls_back_to_db` (Yahoo 503, keyed pair answers `{"result":"error","error-type":"quota-reached"}` → latest `fx_rates` row is returned), `test_keyless_rate` (Yahoo 503, v4 `{"rates": {"ILS": 3.7}}` → 3.7 and stored), `test_yahoo_rate_crossed_through_usd` (ILS=X 3.6, EUR=X 0.9 → ILS→EUR `0.9/3.6`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: live FX fallback through connectors.exchangerate`.

### Task 9: Indicators: connector Fear & Greed, no own yield scaling, never cache None

**Files:**
- Modify: `backend/app/providers/cnn.py`, `backend/app/providers/alternative_me.py` (adapters; delete headers, URLs, `parse` static methods, `normalize_rating`)
- Modify: `backend/app/services/indicators.py` (remove `"scale": 0.1` from `us10y`/`us30y` and the scale code; `_fetch_sentiment_cached` caches only a dict whose `value` is not None, else raises `connectors.BadData`)
- Modify: `backend/tests/test_indicators_providers.py` (now adapter-mapping tests through `web`), `test_indicators_service.py`, `test_markets_indicators_endpoint.py`

**Interfaces:**
- Produces: `CNNFearGreedProvider(client=None).get_fear_greed() -> {"value", "rating", "change"}` and the same on `AlternativeMeFearGreedProvider`, mapped from `FearGreedReading` (`value` and `change` rounded to 2; `change` None stays None).

- [ ] **Step 1: Write failing tests:** `test_indicators_service.py::test_us10y_value_is_connector_scaled` (Yahoo `^TNX` route price 42.5, previous 42.0 → indicator `value 4.25`, `change 0.05`, `change_pct` 1.19), `::test_none_sentiment_is_not_cached` (patched `get_fear_greed` returns `{"value": None, ...}` → result has `error`, `cache.set` not called for `indicators:fear_greed_stocks`), `::test_cnn_blocked_returns_error_not_500` (CNN 418 → `value None`, `error` set).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite (Task 2 CNN/alternative.me pins stay green) → PASS.
- [ ] **Step 5: Commit** `feat: indicators read Fear & Greed through connectors; yield scaling lives in the connector`.

### Task 10: Breadth through the connectors with a 90% gate

**Files:**
- Create: `backend/app/providers/sp500.py`
- Modify: `backend/app/services/breadth.py` (delete `httpx`, `yfinance`, `io`, `WIKI_*`, `_download_chunk_closes`, `_chunk`, `CHUNK_SIZE`, `pd.read_html`)
- Modify: `backend/requirements.txt` (drop `lxml` if nothing else needs it: grep first)
- Test: `backend/tests/test_breadth.py`

**Interfaces:**
- Produces: `async def constituent_symbols() -> list[str]` in `providers/sp500.py` (`connectors.sp500.fetch_sp500_constituents()` → `[c.symbol for c in ...]`; Yahoo form already).
- Produces: `BREADTH_MIN_FRACTION = 0.9`; `compute_and_store_breadth()`:
  1. `constituent_symbols()`; on any `SourceError` log a warning with the class name and use `_load_fallback_constituents()`; empty list → `RuntimeError`.
  2. `YahooFinanceProvider().download_closes(symbols)` (closed in `finally`); its `SourceError`s propagate.
  3. `connectors.expect(list(bulk.closes), min_fraction_of=len(symbols), fraction=BREADTH_MIN_FRACTION, source="yahoo", what="breadth closes")`.
  4. Frame: one column per symbol from `bulk.closes[sym]` (date → close), `DatetimeIndex`, sorted ascending; `compute_breadth_from_closes` (unchanged).
  5. If either `s5fi` or `s5th` `value` is None → raise `connectors.Incomplete`.
  6. Only then write both cache keys. On every failure path nothing is written and the job raises (the heartbeat records it).

- [ ] **Step 1: Write failing tests** in `test_breadth.py` (patch `providers.sp500.constituent_symbols` and `YahooFinanceProvider.download_closes`; `FakeCache` for `app.services.breadth.cache`):
  - `test_partial_download_keeps_old_value_and_fails`: 100 symbols, closes for 89 → `pytest.raises(connectors.Incomplete)`; the cached `breadth:s5fi` value from before is unchanged.
  - `test_ninety_percent_is_enough`: closes for 90 of 100 (250 days each) → both keys written with `computed_at`.
  - `test_constituents_fall_back_to_bundled_list`: `constituent_symbols` raises `connectors.Incomplete` → `download_closes` is called with the bundled list (contains `"BRK-B"`).
  - `test_download_rate_limited_fails_without_write`: `download_closes` raises `connectors.RateLimited` → raises, nothing written.
  - `test_none_result_is_not_cached`: closes only 30 days long (no 50-day SMA) → raises `Incomplete`, nothing written.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `fix: breadth needs prices for 90% of constituents and keeps the last good value`.

### Task 11: News through `connectors.marketaux`

**Files:**
- Create: `backend/app/providers/marketaux.py`
- Modify: `backend/app/services/news.py` (delete `self.client`, `httpx`, the URL), `backend/app/routers/news.py` (`/sync`)
- Test: `backend/tests/test_news_sync.py`

**Interfaces:**
- Produces: `MarketauxProvider(api_key: str, client=None)` with `get_news(limit: int = 50) -> list[connectors.marketaux.MarketauxArticle]` (`language="en"`, `filter_entities=True`) and `close()`.
- `NewsService.sync_news() -> int`: no key → 0 (unchanged). A `SourceError` is no longer swallowed: it rolls back and re-raises. Mapping per article: `title`, `summary = (snippet or description or "")[:500]`, `url`, `publisher = source or "Unknown"`, `published_at`, `sentiment_score = (sentiment_score or 0) / 10.0`, link to the first entity symbol that is a known asset (relevance 0.9, else `asset_id None`, 0.5); skip URLs already stored.
- `GET /api/news/sync`: a `SourceError` → HTTP 502 `{"detail": "news source unavailable"}`.

- [ ] **Step 1: Write failing tests:** `test_sync_inserts_and_links` (two articles, one with entity `AAPL` that is an asset → 2 rows, one linked), `test_sync_skips_existing_url`, `test_snippet_none_uses_description`, `test_sync_source_error_is_502` (route 500 → endpoint returns 502, no rows).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: news sync reads MarketAux through connectors and reports failures`.

### Task 12: Clean-up, CLAUDE.md, image build

**Files:**
- Modify: `CLAUDE.md`, `backend/requirements.txt` (only if Task 10 left something), any leftover imports
- Test: full suite; Docker build

- [ ] **Step 1: Verify no inbound HTTP is left.** `grep -rnE "httpx|requests\.|yfinance|aiohttp|read_html|finance\.yahoo|coingecko\.com|polygon\.io|finnhub\.io|alphavantage|exchangerate-api|dataviz\.cnn|alternative\.me|wikipedia\.org|marketaux\.com" backend/app backend/scripts` → only `app/providers/telegram.py` (outbound), `app/logging_config.py` (logger names) and `app/services/log_redaction.py` may match. Remove any other match.
- [ ] **Step 2: Update `CLAUDE.md`:** repo layout (`providers/` = thin adapters over `connectors`, no HTTP; `source_store.py`); a "Source layer" convention paragraph (dependency pin and how to bump it, breaker + `source_status` table + `CRITICAL_SOURCES`, connectors errors propagate from adapters, `YAHOO_REQUESTS_PER_SECOND`); jobs table (`breadth_snapshot` 90% gate and keep-last-value; `movers_refresh` row: every 15 min, fails if any region failed, never replaces the stale copy; `eod_catchup`: `NotFound` is "no data", a cool-down is a failure); Health (`sources` section, `source_<name>` checks non-critical unless listed); indicators (yield scaling now in the connector, `value: null` never cached); Gotchas: replace the "×10 yield" and "minor units via `currency_units.py`" bullets (the connector does both; `^TNX`/`^TYX` quotes everywhere, incl. watchlists and alerts, are now in percent — an existing price alert on `^TNX` set in the old ×10 units would need editing); Migrations: `0005` adds `source_status`; Tests: the `web` fixture and the network guard.
- [ ] **Step 3: Run** `.venv/bin/python -m pytest -q` → all pass; record counts.
- [ ] **Step 4: Build** `DOCKER_BUILDKIT=1 docker build --secret id=corp_ca,src=/Users/ziv.a/certs/sfw-esh-root-ca.pem -f backend/Dockerfile.prod -t navigator-api:collectors-test backend` (from the worktree root) and the dev `backend/Dockerfile` the same way tagged `navigator-api-dev:collectors-test`; then `docker run --rm --entrypoint python navigator-api:collectors-test -c "import connectors, connectors.yahoo, yfinance; print(connectors.__name__)"`.
- [ ] **Step 5: Commit** `docs: CLAUDE.md for the connectors source layer`.
