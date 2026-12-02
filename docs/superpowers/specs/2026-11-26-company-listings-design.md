# Company listings: one company, several exchanges

Date: 2026-11-26. Repos: **navigator** (branch `feat/company-links`, from `origin/main` 246ad8b) and **trender** (branch `feat/company-links`, from `feat/insider-trades` d4fad05). This same document is committed to both repos.

## Why

Trender exists to surface action items: buy, and sell or trim exhausted positions. Its signals come from SEC filings, insider buys, Congress trades, influencer cashtags and technicals. Navigator is the source of truth for what the owner holds, and trender syncs positions from it.

Many Israeli companies trade both in New York and in Tel Aviv: Teva is `TEVA` on NYSE and `TEVA.TA` on TASE. Almost every signal source speaks the US ticker: SEC lists only US tickers, insider (Form 4) and Congress trades name US tickers, and the cashtag regex reads `$TEVA.TA` as `TEVA`. Today both apps key everything by the exact Yahoo symbol, so an insider buy or a cluster of `$TEVA` mentions never reaches a `TEVA.TA` holding. The owner may hold either listing, or both.

Goal: a signal about a company reaches every listing of that company that trender tracks, so it lands on whichever one the owner actually holds.

## Decisions the owner made

1. **Linking is automatic, with unlink.** Navigator links stock listings whose Yahoo long names match exactly. The owner can unlink a wrong pair, and an unlink is remembered.
2. **Option A.** Navigator keeps a company record that includes sister listings the owner does not hold or watch. The export to trender carries a `company` field. Trender fans insider, Congress, SEC and cashtag signals out to every tracked listing of the company, marked "via TEVA (NYSE)", with one push per company. Price and technical alerts are not copied.
3. **Portfolio display: two rows plus a "same company" tag.** One row per listing stays as today, with a small tag. There is no combined company row.

## Goals

- If the owner holds only `TEVA.TA`, an insider buy, a Congress purchase, a new SEC filing or a cashtag signal on `TEVA` produces an alert on `TEVA.TA`.
- If the owner holds both, each listing gets the alert. Telegram gets a single push for the company.
- The owner can see on the Portfolio page which rows are the same company, and can unlink a wrong match.
- Existing assets get linked once, with a backfill.

## Non-goals

- A combined company row or company-level exposure totals (decision 3).
- Manual "link these two" in the UI. Linking is automatic only. Manual linking can come later if the automatic match misses something.
- ETFs, funds and crypto. A fund's UCITS and US versions are different funds.
- Copying price alerts, stops, targets or technicals across listings. They are in each listing's own currency.
- Trender's future action agent. This work gives it signals on the held listing and a company lookup. It does not build the agent.
- ISIN/CUSIP data. Yahoo's free endpoints do not return it.

## Anti-goals (failure even if it "works")

- Asset creation failing or slowing noticeably because the company search failed. Linking is best-effort.
- A wrong link that the owner cannot undo, or that comes back after unlinking.
- Duplicate Telegram pushes for one event on one company.
- Older trender breaking on the new export, or newer trender breaking on an older Navigator.
- Quantities, costs or tokens in logs or script output.

## Facts this rests on (verified 2026-11-21/26)

- Yahoo search (`/v1/finance/search?q=TEVA`) returns `TEVA` (NYQ) and `TEVA.TA` (TLV), both with `longname` "Teva Pharmaceutical Industries Limited". The same holds for ESLT/ESLT.TA and NICE/NICE.TA. Results also include options and unrelated companies, which are filtered by `quoteType == EQUITY` and the exact long name.
- Yahoo chart meta also carries `longName` for a symbol (`TEVA.TA` → the same string).
- Navigator `Asset.name` comes from the client (often Yahoo's short name), so it cannot be the match key. The long name is fetched from Yahoo.
- Navigator on main runs Alembic (0001→0003) on container start via `python -m app.migrate`. A new table means migration 0004. `tests/test_pg_migrations.py` checks models against migrations on a throwaway Postgres (opt-in `TEST_POSTGRES_URL`).
- Navigator's portfolio page already has each holding's base-currency value. The tag needs no change to `services/portfolio.py`.
- Trender: `tracked_assets.symbol` is unique, and one row equals one Yahoo symbol. Child data (alerts, posts, indicator values, navigator_links) hangs off `tracked_assets.id`. Holdings live on `navigator_links` (held, by `navigator_asset_id`).
- Trender's signal sources that look up assets by exact symbol:
  - insider `_tracked_asset` (`app/insider/signals.py`)
  - Congress `_tracked_asset` with `symbol_variants` (`app/congress/signals.py`)
  - the SEC filing indicator, `edgar.Company(asset.symbol)` (`app/indicators/sec_filings.py`)
  - the cashtag linker, `post.asset_id` set on an exact match (`app/discovery/linker.py`)
  - signal_monitor's `DiscoveryCandidate.symbol == asset.symbol` (`app/workers/signal_monitor.py`)
- Trender's Alembic head on `feat/insider-trades` is `a5b6c7d8e9f0`. `feat/track-record` will also add a revision, so whichever merges second re-chains.
- Trender's `NavigatorAsset` model uses `extra="ignore"`, so an added export field is invisible to older trender.

## Approaches considered

- **A. Company record in Navigator, including unheld sister listings. Trender fans signals out at the source. Chosen.** It covers the main case (holding only `TEVA.TA`), keeps Navigator the source of truth, gives the owner a place to unlink, and needs no change to trender's alert list or push path, because they already work per listing.
- **B. Link only assets Navigator already has (`company_id` on the asset).** It is cheaper, but if the owner holds only `TEVA.TA` there is nothing to link to, so the main case fails. Rejected.
- **C. Trender discovers sister listings itself.** Navigator would be untouched, but Navigator would stop being the source of truth and the owner would have no place to unlink. Rejected.

Within A, fan-out could also be done at read time: signals stay on `TEVA`, and readers join by company. That was rejected because trender has no reader that does such a join yet. The alert list, Telegram pushes and the future agent all read per listing, so writing onto the tracked listing works everywhere at once.

## Design: Navigator

### Data (migration 0004)

- **`companies`**
  - `id` (uuid string PK), `name` (the Yahoo long name as shown), `name_key` (normalized long name: casefolded, whitespace collapsed; unique), `created_at`.
- **`company_listings`**
  - `id` PK, `company_id` FK → companies (cascade delete), `symbol` (Yahoo symbol, **unique**), `exchange` (Yahoo venue code, e.g. NYQ/TLV), `exchange_name` (Yahoo `exchDisp`, e.g. "NYSE", "Tel Aviv"), `currency` (nullable, normalized major code when known), `created_at`.
  - A listing does not need to be a Navigator asset. An asset's company is found by `company_listings.symbol == assets.symbol`. There is no FK on `assets`, so the asset table stays untouched.
- **`company_link_exclusions`**
  - `id` PK, `name_key`, `symbol`, `created_at`, unique (`name_key`, `symbol`). An unlink writes a row here, and auto-linking never adds that symbol to a company with that name key again.

### Auto-linking (`services/company_links.py`)

`link_symbol(db, symbol)` is best-effort and never raises to the caller. It logs symbol and outcome only. Steps:

1. Read the symbol's long name from Yahoo chart meta (add `longName` to `get_chart_meta`'s return). If there is none, stop.
2. Run Yahoo search twice: by the base ticker (the symbol with a known Yahoo venue suffix removed — `.TA .L .DE .F .PA .AS .MI .MC .ST .CO .HE .OL .BR .LS .VI .IR .T .HK .SS .SZ .KS .TW .SI .NS .BO`; class suffixes such as `BRK-B` or `.B` are left alone) and by the long name. Merge the results by symbol. A new provider method returns raw `symbol`, `exchange`, `exchDisp`, `quoteType` and `longname`, because the existing `search()` drops `longname`.
3. Keep results where `quoteType == EQUITY`, `name_key(longname) == name_key(long name)`, the venue is in `VENUE_REGION` (asset_identity's known exchanges, which drops OTC and minor German venues), and (`name_key`, symbol) is not excluded. The asset's own symbol is always included, subject to its own exclusion.
4. If fewer than two listings remain, do nothing. Otherwise get or create the company by `name_key` and upsert listings.
   - A symbol already in another company stays there. The first match wins, and a warning is logged.
   - Races are handled like asset creation: select, insert, catch IntegrityError, re-select.
5. Listing currency comes from chart meta if fetched, otherwise null. The tag does not need it, and the export sends what is known.

It runs on these triggers:

- **`POST /api/assets/`** for `asset_type == stock`, as a FastAPI `BackgroundTask` after the response, with its own DB session. The 201 response is not delayed and does not include the company; the frontend reloads companies after adding a holding. A Yahoo failure or the 10-second total budget is logged and swallowed.
- **Backfill:** `python -m scripts.link_companies` dry-runs over every stock asset and prints symbol → company name and listing symbols only. `--apply` writes. Re-running is safe. Deploy order: migrate (automatic), then the dry run, then `--apply`.
- **`POST /api/companies/relink`** runs the same backfill from the app (for the owner, after adding many assets).

`scheduler.py` is not touched, so there is no nightly relink.

### API (`routers/companies.py`, prefix `/api/companies`)

- `GET /` lists companies: `[{id, name, listings: [{symbol, exchange, exchange_name, currency}]}]`. Only companies with two or more listings are returned.
- `DELETE /{company_id}/listings/{symbol}` unlinks:
  - It removes the listing and writes an exclusion for (`name_key`, symbol).
  - If one listing is left, the company is deleted, but its exclusions are kept.
  - It returns 204, or 404 if the listing is not in that company.
- `POST /relink` runs auto-linking over all stock assets and returns counts.

### Export (`/api/export/positions`, still `schema_version` 1)

`ExportedAsset` gains an optional field, `company: {company_id, name, listings: [{symbol, exchange, exchange_name, currency}]} | null`. It is set when the asset's symbol belongs to a company with two or more listings, and the listings include the asset itself. It is a plain DB read, like the rest of the export. Older trender ignores it.

### Frontend

- `api.ts` gets `getCompanies()` and `unlinkListing(companyId, symbol)`. `PortfolioContext` (or a small hook) loads the companies once with the holdings and maps symbol → company.
- `PortfolioTable`: a row whose symbol is in a company gets a small tag next to the symbol, such as "Same company as TEVA.TA" when another listing is also in the portfolio, or "Also on NYSE: TEVA" when none is.
  - Clicking it opens a popover with the company name, each listing (symbol and exchange name), and an "Unlink" button on each listing.
  - Unlink calls the API and refreshes the companies.
- One row per listing stays. Totals are unchanged.
- The watchlist page is out of scope.

## Design: trender

### Data (migration after `a5b6c7d8e9f0`)

- **`companies`**: `id` int PK, `navigator_company_id` (unique), `name`, `updated_at`.
- **`company_listings`**: `id` PK, `company_id` FK → companies (cascade delete), `symbol` (**unique**), `exchange`, `exchange_name`, `currency`.

These are separate from `tracked_assets` on purpose. A listing such as `TEVA` can be known without being tracked.

### Sync (`navigator_sync`)

- `NavigatorAsset` gains `company: NavigatorCompany | None = None`.
- After a successful sync, trender replaces its company tables with the companies in the payload, deduplicated by `navigator_company_id`. Companies no longer present are deleted. This runs in the same transaction as the link updates, and only when the fetch and parse succeeded, so a failed sync never wipes companies.
- An older Navigator sends no `company` field. Trender then has no companies, and every signal path behaves exactly as today.

### Company lookup (`app/companies/lookup.py`)

- `sibling_symbols(db, symbol) -> list[str]` returns the listings of that symbol's company, with the symbol itself first, or `[symbol]` if it has no company. It also checks `symbol_variants` (BRK.B/BRK-B) so the Congress matching still works.
- `tracked_listings(db, symbols, asset_types=None) -> list[TrackedAsset]` returns **every** active tracked asset among those symbols, held or not (decision 2: "each tracked listing"). Held listings come first (an active `navigator_links` row with `held=True`), then the source symbol, then the rest.
- `sec_symbol(db, asset) -> str | None` returns `asset.symbol` if it is in SEC's ticker list. Otherwise it returns the first sibling in that list, or None.
- `via_label(source_symbol, listing)` returns "" when they are equal, otherwise " via TEVA (NYSE)", using the exchange name from `company_listings`.

### Fan-out per source

| Source | Today | After |
|---|---|---|
| Insider buy (`insider/signals.py`) | one alert on the exact-symbol asset, or none | one alert on each tracked listing of the company; title gets `via_label` |
| Congress trade (`congress/signals.py`) | exact symbol or variants | same as insider |
| SEC filing indicator (`indicators/sec_filings.py`) | `edgar.Company(asset.symbol)` (fails for `.TA`) | `edgar.Company(sec_symbol(asset))`, skipped if None; the alert stays on that asset; title gets `via_label` when the SEC symbol differs |
| Cashtag linker (`discovery/linker.py`) | `post.asset_id` = exact match only | exact match if tracked, else the first tracked sibling (held first). `SymbolMention.symbol` stays the raw cashtag. |
| Discovery candidates in signal_monitor | `DiscoveryCandidate.symbol == asset.symbol` | `DiscoveryCandidate.symbol IN sibling_symbols(asset.symbol)` |
| Price alerts, technicals, price monitor | per listing | unchanged (not copied) |

Insider and Congress alerts keep their existing per-asset dedupe and fold logic (`emit_indicator_alert` keyed on `(asset_id, indicator, event_kind)` plus cooldown/same day, and `_fold_purchase` keyed on accession or filing id), now run once per listing. A copied alert and a later "native" one on the same listing share those keys, so the second is suppressed or folded. That is intended: both describe the same company.

### One push per company

A helper `company_push_once(db, company_id, indicator, event_kind, event_date) -> bool` returns True only for the first caller per key. It is backed by a small table `company_push_log` (unique key, created in the same migration), so it holds across restarts and workers.

- Insider and Congress fan-out walk the listings in `tracked_listings` order (held first) and push for the **first alert actually inserted**. If that listing's alert was suppressed, the next inserted one pushes. If all were suppressed, nothing pushes.
- The key is `(company_id, indicator, event_kind, event_date)`. That matches today's per-asset behaviour, which is one alert row per asset, kind and day, with later same-day filings folded in without a new push.
- The push text uses the pushing listing's symbol as the subject. The title carries `via_label`, and the body adds "Also on: TEVA (NYSE)" for the other tracked listings.
- If `company_push_once` itself fails, the error is logged and no push is sent. The stored alerts stay, as today ("delivery must never undo the stored alert").
- Signal_monitor's and the SEC path's pushes go through the same helper when the asset has a company. Assets without a company push exactly as today.

### Logging

Symbols, counts and company names only. No quantities, costs or tokens.

## Testing

- **Navigator (pytest, no network):**
  - name_key normalization
  - `link_symbol` with a faked Yahoo provider:
    - match on exact long name
    - option, ETF and unknown-venue rows dropped
    - exclusion respected
    - fewer than two listings does nothing
    - a symbol already in another company stays put
    - Yahoo failure is swallowed
  - `POST /assets/` still returns 201 when linking fails
  - companies API list, unlink (exclusion written, company dropped at one listing, 404) and relink
  - the export includes `company` only for linked assets, and existing export tests stay green
  - the backfill script's dry run writes nothing and prints no quantities
  - migration 0004 passes `test_pg_migrations` on a throwaway Postgres container on a free port, never localhost:5432
- **Navigator frontend:** there is no test setup. The tag and unlink are checked in the browser against a local API.
- **Trender (pytest, SQLite):**
  - sync stores, replaces and deletes companies, a missing `company` field leaves the tables empty, and a failed fetch keeps them
  - lookup helpers, including held-first ordering and the variants
  - insider and Congress fan-out: holding only `TEVA.TA` gives an alert on `TEVA.TA` with "via TEVA (NYSE)"; holding both gives two alerts and one push
  - SEC symbol resolution for a `.TA` asset
  - linker fallback to the sibling
  - signal_monitor sibling candidates
  - the migration upgrades and downgrades on SQLite

## Calls made during review (not decided by the owner)

- Fan-out goes to every tracked listing, held or not. Held listings only decide ordering and which one pushes.
- Two share classes with the same Yahoo long name (GOOG/GOOGL) get linked. They are one company, and insider, SEC and Congress signals are company-level, so the link is correct for signals. The tag reads "same company", not "same share".
- Navigator keeps a company after its assets are deleted. It simply drops out of the export until an asset with one of its symbols comes back. There is no pruning.
- Linking runs as a background task after `POST /assets/` returns, so asset creation is never slowed.
- A copied alert shares dedupe keys with that listing's own alerts of the same kind.
- (Found in browser testing.) Sister listings are kept only on US venues or in the asset's own region. Without this, almost every US stock linked to its identical-name XETRA line (AAPL ↔ APC.DE) and every US row got a tag. Signals arrive in US tickers, so a Tel Aviv or Amsterdam holding still gets its US sibling, while a US holding gets no company unless a foreign listing of it is itself in Navigator.

## Left to the builder

- Exact tag wording and popover styling, within the existing shadcn components.
- The search `quotesCount` (around 10) and whether the long-name query is skipped when the base-ticker query already found two or more matches.
- Whether `sibling_symbols` caches per run. Company tables are tiny.
- Commit granularity.

## Rollout

1. Navigator: deploy (0004 runs on start), run `python -m scripts.link_companies`, then `--apply`.
2. Trender: deploy after its migration. The next navigator sync fills the companies.

Either order is safe: each side works without the other's change.

## Coordination

- Trender's new migration chains after `a5b6c7d8e9f0`. `feat/track-record` also adds a revision there, so whichever branch merges second must re-point its `down_revision`.
- Navigator files avoided: `services/fx.py`, `services/portfolio.py`, `tasks/scheduler.py`.
