# Company Listings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Link listings of one company across exchanges (TEVA / TEVA.TA) in Navigator, and fan company-level signals out to every tracked listing in trender.

**Architecture:** Navigator gets three tables (companies, company_listings, company_link_exclusions), best-effort auto-linking from Yahoo long names, a companies API, an optional `company` field on the trender export, and a "same company" tag on the Portfolio table. Trender mirrors companies from the export, adds a lookup module, and makes insider, Congress, SEC, cashtag and signal-rule paths company-aware, with one push per company.

**Tech Stack:** Navigator: FastAPI, SQLAlchemy, Alembic, pytest (SQLite; opt-in Postgres), React/Vite/TS/shadcn. Trender: FastAPI, SQLModel (async), Alembic, pytest-asyncio (SQLite).

**Spec:** `docs/superpowers/specs/2026-11-26-company-listings-design.md` (in both repos). Read it first.

**Worktrees and branches:**
- Navigator: `/Users/ziv.a/repos_/_wt/navigator-company`, branch `feat/company-links`, on `origin/main` 63b8e79.
- Trender: `/Users/ziv.a/repos_/_wt/trender-company`, branch `feat/company-links`, on `origin/master` ebb8a3c.

## Global Constraints

- Never read, open or grep any `.env` file. Use `.env.example` only.
- Never touch `/Users/ziv.a/repos_/trender` or any other worktree.
- Commit locally after each task, with this trailer on every commit: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- No `git push`, no PR, no `gh` account switching.
- Logs and script output: symbols, counts and company names only. Never quantities, costs or tokens.
- No LLM calls and no real network in tests. Fake the Yahoo provider.
- Navigator: do not modify `backend/app/services/fx.py`, `backend/app/services/portfolio.py` or `backend/app/tasks/scheduler.py`.
- Navigator migration id `0004`, down_revision `0003`.
- Trender migration revision `e5a7b9c1d3f4`, down_revision `d4f6a8c0e2b3`. Keep `tests/test_migration_heads.py` green (single head).
- Postgres tests only on a throwaway container on a free 127.0.0.1 port. Never 5432, never someone else's container. Remove it afterwards.
- The export stays `schema_version` 1. The new field is optional and additive.
- Linking is stocks only (`asset_type == stock` / Yahoo `quoteType == EQUITY`).
- Venue suffixes (both repos), exactly: `.TA .L .DE .F .PA .AS .MI .MC .ST .CO .HE .OL .BR .LS .VI .IR .T .HK .SS .SZ .KS .TW .SI .NS .BO`.

## Review Focus

1. **The asset itself is missing from Yahoo's search results, or a symbol appears twice.** The asset's own symbol is still a listing, and nothing is duplicated. Test in N2.
2. **Unlink, then relink.** The excluded symbol is never re-added. A company left with one listing is deleted and is not recreated with one listing. Test in N3.
3. **Two exported assets in the same company** (the owner holds both listings) give one trender company, not two or an IntegrityError. Test in T2.
4. **An older Navigator payload without `company`** syncs without error and leaves no companies. A failed fetch leaves the companies untouched. Test in T2.
5. **Holding both listings, the same insider buy processed twice** (a re-run or the next scan) gives no second push. Test in T4.

---

## Navigator

All paths relative to `/Users/ziv.a/repos_/_wt/navigator-company/backend` unless they start with `frontend/`. Run tests with `.venv/bin/python -m pytest -q` (create the venv from `requirements.txt` if it is missing; for corporate CA use `SSL_CERT_FILE`/`PIP_CERT` bundles under /tmp only).

### Task N1: Company tables, migration 0004, pure helpers

**Files:**
- Create: `app/models/company.py`, `alembic/versions/0004_company_links.py`, `app/services/company_links.py` (helpers only in this task)
- Modify: `app/models/__init__.py` (register the models)
- Test: `tests/test_company_links.py`

**Interfaces:**
- Produces:
  - `Company`: table `companies`. `id` String PK (uuid4 str), `name` String not null, `name_key` String not null unique, `created_at` DateTime(tz) server_default now.
  - `CompanyListing`: table `company_listings`. `id` String PK, `company_id` String FK `companies.id` ondelete CASCADE not null (index), `symbol` String not null unique, `exchange` String null, `exchange_name` String null, `currency` String null (plain string, not the enum), `created_at`. Relationship `Company.listings` with cascade="all, delete-orphan", ordered by `created_at`, `symbol`.
  - `CompanyLinkExclusion`: table `company_link_exclusions`. `id` String PK, `name_key` String not null, `symbol` String not null, `created_at`, UniqueConstraint(`name_key`, `symbol`, name=`uq_company_link_exclusions_key_symbol`).
  - `name_key(name: str) -> str` and `base_ticker(symbol: str) -> str`, both in `app/services/company_links.py`.

- [ ] **Step 1: Write failing tests**

```python
def test_name_key_normalizes_case_and_spaces():
    assert name_key("  Teva Pharmaceutical   Industries Limited ") == "teva pharmaceutical industries limited"
    assert name_key("NICE Ltd.") == name_key("nice ltd.")

def test_base_ticker_strips_only_venue_suffixes():
    assert base_ticker("TEVA.TA") == "TEVA"
    assert base_ticker("VOD.L") == "VOD"
    assert base_ticker("teva") == "TEVA"
    assert base_ticker("BRK-B") == "BRK-B"
    assert base_ticker("BRK.B") == "BRK.B"

def test_company_listing_symbol_unique(db):  # use the repo's SQLite session fixture
    # two listings with the same symbol -> IntegrityError
    ...

def test_exclusion_unique_per_name_key_and_symbol(db): ...
```

- [ ] **Step 2: Run** `pytest -q tests/test_company_links.py`. Expected: FAIL (import error).
- [ ] **Step 3: Implement the models, the helpers and migration 0004.** The migration hand-writes the three tables and the unique constraints, matching the models exactly (`test_pg_migrations` compares metadata with migrations), with a `downgrade` that drops them.
- [ ] **Step 4: Run** `pytest -q tests/test_company_links.py`. Expected: PASS. Run the full suite: `pytest -q`. Expected: no new failures.
- [ ] **Step 5: Postgres lane.** Start a throwaway `postgres:15` on a free 127.0.0.1 port (e.g. `-p 127.0.0.1:55433:5432`), then run `TEST_POSTGRES_URL=... pytest -q tests/test_pg_migrations.py`. Expected: PASS. Remove the container.
- [ ] **Step 6: Commit.** `feat(companies): company, listing and exclusion tables (migration 0004)`

### Task N2: Yahoo long name, listing search and `link_symbol`

**Files:**
- Modify: `app/providers/yahoo.py` (`get_chart_meta` adds `"longName": meta.get("longName")`, plus a new `search_listings`)
- Modify: `app/services/company_links.py`
- Test: `tests/test_company_links.py`

**Interfaces:**
- Consumes: N1 models and helpers. `VENUE_REGION` from `app/services/asset_identity.py`.
- Produces:
  - `YahooFinanceProvider.search_listings(query: str, limit: int = 10) -> List[Dict]`, where each dict is `{"symbol", "exchange", "exchange_name", "quote_type", "long_name"}` from Yahoo `symbol`, `exchange`, `exchDisp`, `quoteType`, `longname`. It is unfiltered and raises httpx errors.
  - `@dataclass LinkResult(status: str, company_id: Optional[str], symbols: List[str], company_name: Optional[str] = None)`. `status` is one of `"linked"`, `"no_match"`, `"no_long_name"`, `"error"`.
  - `async def link_symbol(db: Session, symbol: str, provider: YahooFinanceProvider | None = None, apply: bool = True) -> LinkResult`. It never raises. With `apply=False` it writes nothing.
  - `async def relink_all(db: Session, provider=None, apply: bool = True) -> Dict[str, int]`, over every `Asset` with `asset_type == STOCK`, keyed `linked/no_match/no_long_name/error`.
  - `async def link_symbol_background(symbol: str) -> None`. It opens its own `SessionLocal()`, runs `link_symbol` under `asyncio.wait_for(..., timeout=10)`, always closes the session, and only logs on failure.

The algorithm follows the spec, "Auto-linking", steps 1–5:
- Use chart meta `longName`. If it is missing, return `no_long_name`.
- Search `base_ticker(symbol)` and the long name, and merge by upper-cased symbol.
- Keep a result if `quote_type == "EQUITY"`, `name_key(long_name)` is equal, `exchange in VENUE_REGION`, and it is not excluded. Always add the asset's own symbol unless it is excluded.
- With fewer than two listings, return `no_match`.
- Otherwise get or create the company by `name_key`.
- Insert missing listings. Skip a symbol already in a different company and log a warning with symbols only.
- Set `currency` on the asset's own listing from chart meta. Others stay null.
- Commit. On IntegrityError, roll back and retry the get-or-create once.
- Any other exception returns `error`.

- [ ] **Step 1: Write failing tests** with a `FakeYahoo` that returns canned `get_chart_meta` / `search_listings`:

```python
async def test_links_exact_long_name_across_venues(db):
    # meta TEVA.TA longName "Teva Pharmaceutical Industries Limited";
    # search -> TEVA (NYQ, EQUITY, same longname), TEVA.TA (TLV), TEVA option (OPR, OPTION), LFIN11.SA (SAO, other name)
    r = await link_symbol(db, "TEVA.TA", provider=fake)
    assert r.status == "linked" and sorted(r.symbols) == ["TEVA", "TEVA.TA"]
    assert db.query(CompanyListing).count() == 2

async def test_own_symbol_included_even_if_search_omits_it_and_dupes_merged(db): ...   # Review Focus 1
async def test_unknown_venue_and_etf_rows_dropped(db): ...
async def test_single_listing_is_no_match_and_writes_nothing(db): ...
async def test_excluded_symbol_not_added(db): ...
async def test_symbol_in_other_company_stays_put(db): ...
async def test_yahoo_error_returns_error_and_does_not_raise(db): ...
async def test_apply_false_writes_nothing(db): ...
async def test_rerun_is_idempotent(db): ...
async def test_relink_all_counts_stocks_only(db): ...
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** as described. Add a provider test that `get_chart_meta` returns `longName`, using whatever HTTP mocking `tests/test_yahoo_normalization.py` uses.
- [ ] **Step 4: Run** the file, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(companies): auto-link stock listings by exact Yahoo long name`

### Task N3: Companies API, background link on create, backfill script

**Files:**
- Create: `app/schemas/company.py`, `app/routers/companies.py`, `scripts/link_companies.py`
- Modify: `app/main.py` (`include_router(companies.router, prefix="/api/companies", tags=["companies"])`), `app/routers/assets.py` (`create_asset` takes `background_tasks: BackgroundTasks`; after commit, if the type is stock, `background_tasks.add_task(link_symbol_background, symbol)`), `app/services/company_links.py`, `CLAUDE.md` (a Gotchas line: backfill deploy order and the script)
- Test: `tests/test_companies_api.py`, `tests/test_link_companies_script.py`

**Interfaces:**
- Consumes: N2.
- Produces:
  - Schemas `CompanyListingOut(symbol: str, exchange: Optional[str], exchange_name: Optional[str], currency: Optional[str])` and `CompanyOut(id: str, name: str, listings: List[CompanyListingOut])`.
  - Service functions:
    - `list_companies(db) -> List[CompanyOut]`: only companies with two or more listings, sorted by name.
    - `companies_by_symbol(db, symbols: Iterable[str]) -> Dict[str, CompanyOut]`: two or more listings only.
    - `unlink_listing(db, company_id: str, symbol: str) -> bool`: writes the exclusion `(company.name_key, symbol)`, deletes the listing, deletes the company if one listing or fewer is left, commits. Returns False if not found.
  - Routes:
    - `GET /api/companies/` returns `List[CompanyOut]`.
    - `DELETE /api/companies/{company_id}/listings/{symbol}` returns 204, or 404 with detail "listing not in company".
    - `POST /api/companies/relink` returns `{"linked": n, "no_match": n, "no_long_name": n, "error": n}`.
  - Script: `python -m scripts.link_companies [--apply]` prints one line per linked stock, `SYMBOL -> Company Name: SYM1, SYM2`, then a counts line, then `dry run: nothing written` unless `--apply`. It exits 1 only when every lookup returned `error` and there was at least one stock. Otherwise it exits 0.

- [ ] **Step 1: Write failing tests:**
  - GET lists only companies with two or more listings
  - DELETE writes an exclusion, and a relink afterwards (fake provider) does not re-add the symbol (Review Focus 2)
  - DELETE on a two-listing company deletes the company, and its exclusion row remains
  - DELETE unknown → 404
  - POST relink returns counts (patch the provider)
  - `POST /api/assets/` for a stock still returns 201 when `link_symbol_background` raises or the provider errors (patch `derive_listing` as the existing asset tests do)
  - the background task is scheduled for stocks and not for crypto or ETFs
  - script dry run writes nothing, prints no quantities and exits 0; `--apply` writes; all-error exits 1
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** The router stays thin and calls the service.
- [ ] **Step 4: Run** the files, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(companies): companies API, unlink, relink, link on create and backfill script`

### Task N4: Export `company` field

**Files:**
- Modify: `app/schemas/export.py`, `app/services/export.py`
- Test: `tests/test_export.py`

**Interfaces:**
- Consumes: `companies_by_symbol` (N3).
- Produces: `ExportedCompanyListing(symbol, exchange: Optional[str], exchange_name: Optional[str], currency: Optional[str])`, `ExportedCompany(company_id: str, name: str, listings: List[ExportedCompanyListing])`, and `ExportedAsset.company: Optional[ExportedCompany] = None`. `schema_version` stays 1.

- [ ] **Step 1: Write failing tests:**
  - a held TEVA.TA whose company has TEVA and TEVA.TA → `company.listings` symbols == {"TEVA", "TEVA.TA"} and `company_id` set
  - an asset without a company → `company is None`
  - a one-listing company → `None`
  - existing export tests unchanged
- [ ] **Step 2–4:** Run (FAIL), implement with one query for all symbols (no provider calls), run the file and full suite (PASS).
- [ ] **Step 5: Commit.** `feat(export): optional company field on exported assets`

### Task N5: Portfolio "same company" tag and unlink

**Files:**
- Modify: `frontend/src/lib/types.ts`, `frontend/src/lib/api.ts`, `frontend/src/components/portfolio/PortfolioTable.tsx`
- Create: `frontend/src/hooks/useCompanies.ts`

**Interfaces:**
- Consumes: N3 routes.
- Produces:
  - Types `CompanyListing {symbol; exchange: string|null; exchange_name: string|null; currency: string|null}` and `Company {id; name; listings: CompanyListing[]}`.
  - `api.getCompanies(): Promise<Company[]>`, `api.unlinkCompanyListing(companyId, symbol): Promise<void>`.
  - `useCompanies(): { bySymbol: Map<string, Company>; refresh(): Promise<void> }`. It loads on mount and re-fetches when the set of held symbols changes. Linking runs in the background after add, so it also re-fetches once, 4 s after that change.

Behaviour:
- A row whose symbol is in `bySymbol` shows a small `Badge` (variant outline) after the symbol.
  - If another listing of the company is also a portfolio row, the text is `Same company as {otherSymbol}`.
  - Otherwise it is `Also on {exchange_name or exchange}: {symbol}` for the first other listing.
- Clicking the badge opens a `Popover` with the company name and one line per listing (`symbol · exchange_name`), each with an `Unlink` button. Unlink calls the API, then `refresh()`, and shows a toast via the existing toast hook.
- No combined rows. Totals are untouched.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Run `cd frontend && npm run lint && npm run build`. Expected: no new lint errors in touched files, and the build succeeds.
- [ ] **Step 3: Commit.** `feat(ui): same-company tag with unlink on the portfolio table`

(Browser verification is done by the lead after the backend tasks, against a local API with seeded TEVA/TEVA.TA rows.)

---

## Trender

All paths relative to `/Users/ziv.a/repos_/_wt/trender-company`. Run tests with the repo venv: `.venv/bin/python -m pytest -q` (create it from the project's requirements if it is missing). Use `-m "not slow"` while iterating, and the full suite before each commit.

### Task T1: Company tables and migration

**Files:**
- Create: `app/models/company.py`, `alembic/versions/e5a7b9c1d3f4_company_listings.py`, `app/companies/__init__.py`, `app/companies/venues.py`
- Modify: `app/models/__init__.py`
- Test: `tests/test_models/test_company_models.py`

**Interfaces:**
- Produces:
  - `Company` (table `companies`): `id: int | None` PK, `navigator_company_id: str` unique index, `name: str`, `updated_at: datetime`.
  - `CompanyListing` (table `company_listings`): `id` PK, `company_id: int` FK `companies.id` (ondelete CASCADE), `symbol: str` unique index, `exchange`, `exchange_name`, `currency` (all `str | None`).
  - `CompanyPushLog` (table `company_push_log`): `id` PK, `company_id: int`, `indicator: str`, `event_kind: str`, `event_date: date`, `created_at: datetime`, UniqueConstraint(`company_id`, `indicator`, `event_kind`, `event_date`, name `uq_company_push_log_key`).
  - `app/companies/venues.py`: `VENUE_SUFFIXES` (the Global Constraints list) and `has_venue_suffix(symbol: str) -> bool`.
- Follow the SQLModel style in `app/navigator_sync/models.py` and the migration style of `c3e5a7b9d1f2_add_navigator_sync_tables.py`.

- [ ] **Step 1:** Failing tests: models create and enforce uniqueness (listing symbol, push-log key); `has_venue_suffix("TEVA.TA")` is True; `has_venue_suffix("BRK.B")` and `has_venue_suffix("TEVA")` are False.
- [ ] **Step 2–4:** Run (FAIL), implement models and the migration (upgrade and downgrade), run the tests plus `tests/test_migration_heads.py` and the full suite (PASS). If `tests/pg` has an opt-in migration lane, run it on a throwaway container on a free 127.0.0.1 port.
- [ ] **Step 5: Commit.** `feat(companies): company, listing and push-log tables`

### Task T2: Sync companies from the Navigator export

**Files:**
- Modify: `app/navigator_sync/client.py`, `app/navigator_sync/sync.py` (`_reconcile` step 6, before `_prune_runs` / `commit`)
- Create: `app/companies/sync.py`
- Test: `tests/test_navigator_sync/test_company_sync.py`

**Interfaces:**
- Consumes: T1 models.
- Produces:
  - `NavigatorCompanyListing(symbol: str, exchange: str | None = None, exchange_name: str | None = None, currency: str | None = None)` and `NavigatorCompany(company_id: str, name: str, listings: list[NavigatorCompanyListing] = [])`, both `extra="ignore"`.
  - `NavigatorAsset.company: NavigatorCompany | None = None`.
  - `async def replace_companies(db: AsyncSession, assets: Iterable[NavigatorAsset]) -> int`:
    - Dedupes by `company_id` and upper-cases symbols.
    - Upserts `Company` by `navigator_company_id`.
    - Deletes and re-inserts that company's listings explicitly (no reliance on SQLite FK cascade).
    - Deletes companies (and their listings) absent from the payload.
    - A symbol claimed by two companies goes to the first, sorted by `company_id`, with a warning (symbols only).
    - Returns the company count. Does not commit.

- [ ] **Step 1:** Failing tests:
  - a payload with TEVA.TA (company A: TEVA, TEVA.TA) stores one company with two listings
  - TEVA and TEVA.TA both in the payload with the same company → one company (Review Focus 3)
  - a second run without A deletes it
  - a payload without `company` fields → zero companies and no error (Review Focus 4)
  - a failed fetch (`NavigatorFetchError`, via the existing test helpers) leaves the companies as they were (Review Focus 4)
- [ ] **Step 2–4:** Run (FAIL), implement and call `replace_companies(db, export.assets)` inside `_reconcile` step 6, run the file and the full sync test dir (PASS).
- [ ] **Step 5: Commit.** `feat(navigator-sync): mirror Navigator companies on each successful sync`

### Task T3: Company lookup module

**Files:**
- Create: `app/companies/lookup.py`
- Test: `tests/test_companies/test_lookup.py` (add `__init__.py` if the test layout needs it)

**Interfaces:**
- Consumes: T1/T2 models, `TrackedAsset`, `NavigatorLink`, `AssetType`.
- Produces:
  - `async def company_id_for(db, symbol: str) -> int | None`
  - `async def sibling_symbols(db, symbol: str) -> list[str]`: the symbol (upper-cased) first, then the other listings ordered by `company_listings.id`; `[symbol]` if it has no company.
  - `async def tracked_listings(db, symbols: list[str], asset_types: list[AssetType] | None = None) -> list[TrackedAsset]`: active assets whose symbol is in `symbols`. Ordered: held first (an active `NavigatorLink` with `held` True pointing at it), then by position in `symbols`.
  - `async def sec_symbol(db, asset: TrackedAsset) -> str | None`: `asset.symbol` if it has no venue suffix, else the first sibling with no venue suffix, else None.
  - `async def via_label(db, source_symbol: str, listing_symbol: str) -> str`: `""` if equal, else `" via {SOURCE} ({exchange_name or exchange})"`, or `" via {SOURCE}"` when neither is known.
  - `async def also_on_line(db, listings: list[TrackedAsset], pushing: TrackedAsset) -> str`: `""` or `"Also on: TEVA (NYSE)"`, naming the other tracked listings.
  - `async def company_push_once(db, company_id: int, indicator: str, event_kind: str, event_date: date) -> bool`: inserts under `begin_nested()` and flushes. Returns False on IntegrityError (the savepoint is rolled back). Does not commit.

- [ ] **Step 1:** Failing tests for each function, including:
  - held-first ordering when TEVA (tracked, unheld) and TEVA.TA (tracked, held) are both present
  - inactive assets excluded
  - `asset_types` filter
  - `sec_symbol` for TEVA.TA → "TEVA", for a `.TA` with no company → None, for AAPL → "AAPL"
  - `via_label` formats
  - `company_push_once` True then False for the same key, True for a different day
- [ ] **Step 2–4:** Run (FAIL), implement, run (PASS).
- [ ] **Step 5: Commit.** `feat(companies): lookup helpers for sibling listings and per-company push`

### Task T4: Insider and Congress fan-out

**Files:**
- Modify: `app/insider/signals.py`, `app/congress/signals.py`
- Test: `tests/test_insider/test_company_fanout.py`, `tests/test_congress/test_company_fanout.py`

**Interfaces:**
- Consumes: T3 (`sibling_symbols`, `tracked_listings`, `via_label`, `also_on_line`, `company_id_for`, `company_push_once`).
- Produces: in each module, `_tracked_asset(db, symbol)` is replaced by `async def _tracked_assets(db, symbol) -> list[TrackedAsset]`. Insider uses `sibling_symbols(symbol)`; Congress uses the union of `sibling_symbols(v)` over `symbol_variants(ticker)`, keeping order and dropping duplicates. Both go through `tracked_listings(..., [AssetType.STOCK, AssetType.ETF])`, keeping the existing active and type filters.

Behaviour, applied the same way to the purchase alert and the cluster alert paths in both modules:
- Loop over the listings in order, calling the existing alert function per listing. The title gets `via_label(source_symbol, listing.symbol)` inserted right after the listing symbol.
- Push only for the first listing whose alert was actually inserted. If the listing has a company, the push also needs `company_push_once(db, cid, INDICATOR, event_kind, event_date)` to return True.
- The push text appends `also_on_line(...)` to the reason when it is non-empty.
- Existing dedupe and fold (`emit_indicator_alert`, `_fold_purchase`) stay per listing.
- If `company_push_once` raises, log (symbols only) and skip the push. The stored alerts remain.

- [ ] **Step 1:** Failing tests (per module, existing fixtures and factories, with `settings.*_alert_push` enabled and `dispatch_alert` patched to record calls):
  - only TEVA.TA tracked and held, with company {TEVA, TEVA.TA}, and an insider buy for TEVA → one alert on TEVA.TA whose title contains "via TEVA (NYSE)", one push
  - TEVA and TEVA.TA both tracked → two alerts and one push, made by the held listing
  - no company → behaviour identical to today (an existing-style assertion)
  - the same buy processed again on the same day → no second push (Review Focus 5)
  - Congress with ticker `BRK.B`, tracked `BRK-B`, no company → still matched (variants preserved)
- [ ] **Step 2–4:** Run (FAIL), implement, run both test dirs and the full suite (PASS).
- [ ] **Step 5: Commit.** `feat(signals): fan insider and Congress alerts out to every listing of the company`

### Task T5: SEC filings, cashtag linker, signal rules

**Files:**
- Modify: `app/indicators/sec_filings.py`, `app/discovery/linker.py`, `app/workers/signal_monitor.py`
- Test: `tests/test_indicators/test_sec_company.py`, `tests/test_discovery/test_linker_company.py`, `tests/test_workers/test_signal_monitor_company.py`

**Interfaces:**
- Consumes: T3.

Behaviour:
- **SEC.** `compute` resolves `sym = await sec_symbol(db, asset)`. If it is None, return no values (no edgar call). Otherwise fetch filings for `sym`. The alert title becomes `New SEC filing: {asset.symbol}{via_label(sym, asset.symbol)} ({forms})`. If the SEC path dispatches a push anywhere, gate it with `company_push_once(db, cid, "sec_filings", event_kind, event_date)` when the asset has a company. If it doesn't push, leave it.
- **Linker.** When the symbol is not in `asset_map`, try `tracked_listings(db, await sibling_symbols(db, symbol))` and take the first. `SymbolMention.symbol` stays the raw cashtag.
- **Signal monitor.** The candidate query becomes `DiscoveryCandidate.symbol.in_(await sibling_symbols(db, asset.symbol))`. Evaluate each candidate and use the first that triggers. When the triggering candidate's symbol differs, the reason/title includes `via_label`. Before `dispatch_alert`, if the asset has a company, require `company_push_once(db, cid, "signal_rule", <rule alert type value>, today)`, otherwise store the alert without pushing.

- [ ] **Step 1:** Failing tests:
  - SEC: a TEVA.TA asset with company → `_fetch_recent_filings` is called with "TEVA" (patched), and the title contains "via TEVA"
  - SEC: a `.TA` asset without a company → no fetch
  - SEC: AAPL is unchanged
  - linker: a post with `$TEVA`, only TEVA.TA tracked → `post.asset_id == TEVA.TA.id`, `SymbolMention.symbol == "TEVA"`
  - signal monitor: a rule on TEVA.TA triggers from a TEVA candidate
  - signal monitor: rules on both listings → one push
- [ ] **Step 2–4:** Run (FAIL), implement, run the dirs and the full suite (PASS).
- [ ] **Step 5: Commit.** `feat(signals): company-aware SEC filings, cashtag linking and signal rules`

---

## Notes for reviewers

- Track record (`app/track_record/*`) works on its own symbol domain (influencer calls and price bars by symbol) and is out of scope. A call on `TEVA` is scored on TEVA's prices. The future action agent can use `sibling_symbols` to apply a call to a TEVA.TA holding.
- Technicals, price alerts and price_monitor are intentionally unchanged.
