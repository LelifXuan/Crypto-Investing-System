# Crypto Research Terminal source package

The landing route is `/monitoring-page`: macro conditions, upcoming events and observed
market performance precede asset-level research. `/research-page` retains charts and
trading conditions; normal users no longer enter archive, contract or experiment tools.
Technical-analysis and structure page contents remain protected. Gold, ETF and knowledge
tools retain their URLs and functions in a collapsed sidebar group.

Current scope (user clarification, 2026-10-26): an account-independent trading-opportunity
research terminal. Prioritize opportunity conditions, entry boundaries, invalidation,
exits, evidence freshness and desktop usability. Account management, execution ledgers,
account PnL and trade/data review are outside the current development and delivery scope.
Existing execution backend and historical diagnostic features remain preserved; viewing
opportunities requires no account input, statement import, archive or review workflow.
On 2026-10-30 the user included the retained account, PnL and review backend in
maintenance; this does not imply that complete reconstructed accounting or review UI
has been delivered. The supported deployment is local, single-user SQLite.
See the [current engineering scope](../docs/engineering-guidelines.md) and
[execution plan](../docs/upgrade-maintenance-execution-20261022.md).

Strategy review observations use a separate versioned table. The offline
`scripts/migrate_review_observation.py` checks the schema without writing by default;
`--apply` adds the table only after a verified backup and application shutdown.
Retrospective price estimates retain source evidence and are not account PnL.

Historical price diagnostics (kernel and frozen registration accepted): the account-free local
runner reads verified frozen publications through SQLite read-only mode. It keeps
the complete UTC candidate grid, paired families, fixed-horizon expansion/persistence
and held-segment excursion bounds. `scripts/run_research_diagnostic.py verify`
rebuilds every candidate and report from the actual archives. Local artifacts are
retrospective and are not formal registrations, prospective OOS or actual PnL.
Frozen-source registrations, read-only registration REST and archive references
passed the same-source gate: 5761 tests, 3 existing optional skips, 12 cold pages,
11 SPA transitions and 8 stress flows. The existing duplicate indicator-refresh
OpenAPI warning in these earlier gates was subsequently fixed by giving monitoring observation
refresh its own path. That two-file repair passed 5819 tests (3 existing optional skips, no warnings),
all 12 cold pages, 11 SPA transitions and 8 stress flows on 1406 frozen source files.
Execution jobs and six typed attempt/result routes
passed the integrated gate: 5794 tests, 3 existing optional skips, 12 cold pages,
11 SPA transitions and 8 stress flows. The historical diagnostic UI and a compact
read-only reference directory passed the same-source gate on 1405 frozen source files:
5810 tests, 3 existing optional skips, 12 cold pages, 11 SPA transitions and 8 stress flows.
Actual retained archives passed desktop/tablet UI registration, execution, report and path checks
over all 16 scopes and 2016 candidates. Editing a draft cannot run old saved parameters. See
[contracts and commands](../docs/research-historical-diagnostics.md).

Reference-page readability (2026-10-24): technical cards retain measured facts and
remove generic instructional clauses. Shared divergence disclosures separate price
levels, paired indicators, weekly context, changes and four UTC clocks. Structure
charts measure their annotation gutter instead of reserving a fixed 248px. Canonical
readings, price boundaries and indicator calculations retain their existing meaning.

This repair passed 5609 tests (3 existing optional skips), all 12 cold pages,
11 SPA transitions and 8 stress cases on 1355 unchanged frozen source files.
Ruff, compile/import and 136 JavaScript syntax checks passed. Actual archived
daily/4H inputs rendered nine cards and six finite-data charts per scope; two
tablet sizes also passed full-page checks. Owned backends and temporary databases
were reclaimed. Current feed availability, desktop performance optimization and
the portable rebuild remain separate work.

Device scope (2026-10-24): prioritize desktop loading and interaction performance;
use 2560x1440 as the default browser gate, 2560x1600 for high-screen checks, and
1280x800 / 768x1024 tablets when relevant. Add no phone-specific design or tests;
retain existing narrow-screen styles and regressions.

The latest loading/recovery repair passed 5599 tests (3 existing optional skips),
12 cold pages, 11 SPA transitions and 8 stress cases on 1353 frozen source files.
Research charts/observations settle independently; empty/error motion stops.
Derivatives recovery bypasses empty client caches with 5–60 second read backoff,
preserves same-filter last-known-good charts and never repeats live POSTs in the
recovery loop. Empty refresh jobs fail instead of claiming publication success.
The browser gate now requires finite Chart data. Standard offline runs explicitly
use --fixtures; actual public-cache checks separately rendered three charts in
both desktop/mobile viewports and rejected an all-empty HTTP200 server response.
Proxy Deribit/OKX succeeded; direct access timed out and Binance was partial (418).
Version remains V2.6; the user's running instance and portable package were not
restarted/rebuilt. Whole-project M4/M5/M6 acceptance remains outstanding.

Current product release: **V2.6** (application/package version `2.6.0`, 2026-10-23).
Current source reader: **research-reading-v27**, with 33 rule modules. The original
30 modules retain their archived bytes. The FOMC integration passed full same-source acceptance:
5914 tests, 3 existing optional skips, no warnings, 12 cold pages, 11 SPA transitions and 8 stress flows
on 1426 frozen source files. Canonical desktop/tablet save, expanded archived tables, offline replay,
slow reads, same-scope recovery and route cancellation passed against retained original documents.
The dated policy history never becomes a current-policy or directional confirmation. User runtime
and private portable package remain untouched; remaining M4/M5/M6 work and final delivery continue.
Product and reading versions are separate; archived readings retain their original
module bytes, input identities and replay semantics.

## Current capabilities

- BTC, ETH, HYPE and OKB research across weekly context, daily swings and 4H timing,
  with shared published price inputs, structure, divergence and explicit source gaps.
- Compression observations separate range, true volatility, historical percentile,
  equal-window volume and path efficiency. Append-only box observations freeze
  original bounds and distinguish formation time from actual registration time.
- Participation panes share price anchors and time coordinates for OBV, spot/swap
  CVD and quantity OI. Native daily OBV is supported; missing daily CVD/OI is not
  synthesized. These observations do not establish a breakout direction or probability.
- Conditional strategy registration, revision, closure and normalized price replay.
  New opportunities require no account/equity/exposure/leverage inputs. Suggested
  capital or contract margin is a percentage of total assets, capped at 20%; initial
  5%/10%/20% tiers are conditional rules, not calibrated optimal allocations.
- Research defaults to one adjustable 1% all-in cost reserve per entry notional.
  Completed corresponding-period candle closes determine structural invalidation;
  wick reclaims and protective exits are distinct. Full planned execution is assumed
  for liquid 24/7 assets; intentional scale-outs remain supported.
- Backend immutable experiment attempts and pre-entry three-arm opportunity inventory,
  with tenant boundaries, exact retries, same-root deduplication and bounded history.
  Inventory covers registered opportunities only. Six derived-result/frozen-report
  REST paths, pinned history and archive graph protection are integrated. Missing
  evaluations remain unknown, and reports include every registered opportunity.
  The experiment UI now supports parameter registration, three matched contracts,
  prospective inventory, explicit evaluation and frozen reports. A server catalog
  survives reload; old registrations require explicit bounded adoption.
  No profitability is established.

## Maintenance map

| Path | Responsibility |
| --- | --- |
| `app/main.py`, `app/core/` | Lifecycle, settings, paths and writer transaction boundary |
| `app/api/`, `app/schemas/` | REST registration, handlers, OpenAPI and typed public contracts |
| `app/services/`, `app/repositories/`, `app/db/` | Calculation, orchestration and versioned persistence |
| `app/integrations/`, `app/workers/` | Source adapters and background work |
| `app/web/`, `app/templates/`, `app/static/pages/` | Page routing and vanilla JavaScript SPA |
| `app/static/pages/research/` | Frozen reading graphs, presentation, capture and replay |
| `tests/`, `scripts/` | Domain, integration, browser gates, isolated verification and packaging |
| Repository `runtime_dev/`, `dist/` | Runtime state and generated releases, separate from maintained source |

Money/quantity/price use Decimal or numeric storage; times use UTC. Trading facts
and research registrations are append-only. Preserve original fee currencies and
versioned PnL metadata when implementing the actual ledger. Engineering and UI
authorities are [engineering-guidelines](../docs/engineering-guidelines.md) and
[design-guidelines](../docs/design-guidelines.md); agent gates are in [AGENTS](../AGENTS.md).

## Verification and remaining work

The V2.6 display recheck passed four Playwright cold-start scenarios across
2560×1440 and 390×844: held-response loading followed by content and asset
switching, plus explicit degradation with a real isolated empty database.
Page and console errors were zero; six full-page screenshots were retained.
The running OpenAPI version was `2.6.0`; the owned backend and scratch database
were reclaimed. This release check does not replace later feature acceptance.

The integrated experiment UI/catalog passed 5585 tests with 3 existing optional
skips, 12 cold pages, 11 SPA transitions and 8 stress cases on 1349 frozen files.
Related tests passed 139 cases; bundled Python 3.11 passed 133. All/scope Ruff,
dual-Python compile/format/import and 134 JS syntax checks passed. Sixteen actual
scopes completed parameter/three-contract/opportunity/evaluation/report flows and
catalog discovery in a fresh browser context. All 16 evaluations and 16 reports
were rebuilt independently; 96 old contracts and explicit adoption of 176 old
facts remained exact. Owned instances/scratch were reclaimed. Completed actual
trade scenarios remain zero; this is lineage evidence, not profitability.

Historical result/report backend checkpoint: 5571 tests with 3 existing
optional skips, 12 cold pages, 11 SPA transitions and 8 stress cases on the same
1336-file frozen source. All/scope Ruff, 13-file dual-Python compile/format/import
and 128 JS syntax checks passed. Both Python 3.14 and bundled 3.11 passed 95 related
tests. Sixteen actual archived scopes yielded 16 evaluations and 32 reports,
independently reconstructed from raw data; all archive references passed. No
post-entry prices were supplied, so completed actual scenarios remain zero.
Ninety-six old contracts and three prior archive inventories remain exact/valid.
At that backend-only checkpoint the report UI was not integrated; the later UI/catalog acceptance above supersedes that status.

Historical V2.6 metadata-only checkpoint:

Before the V2.6 bump, Playwright passed 12 cold pages, 11 SPA transitions and 8 stress
cases; 23 loading/degradation tests passed. Research delay-to-content and real empty
database views were also checked at 2560x1440 and 390x844, with full-page screenshots
and zero page/console errors. Owned backends and disposable databases were reclaimed.
The preceding functional baseline passed 5538 tests, with 3 existing optional skips;
that historical count is separate from post-version-bump checks. After the version
bump, 87 related tests and 78 embedded Python 3.11 tests passed, as did a repeat of
12/11/8 browser gates and the two-viewport research checks. OpenAPI reports 2.6.0.
Full/scope Ruff, 128 JS syntax checks, compile and import passed. Full pytest was
not repeated for metadata-only changes; business/reading bytes match the baseline.

Install verification tools with `python -m pip install -e '.[verification]'`.
Install repository hooks with `python -m pre_commit install` from the repository root.
Run `python scripts/run_verification.py --gate all --output <unique-external-run>`,
using an output directory outside the repository. The runner owns its backend,
uses a disposable database, disables workers/warmup and reclaims its runtime.
Do not copy the production history database for page verification.

Current work focuses on opportunity presentation, relevant evidence gaps, freshness,
recovery and desktop performance, followed by runtime and portable delivery checks.
The older diagnostic, account-ledger and PnL roadmap is historical, not a current
delivery requirement. Internal correctness tests and evidence traceability remain required.
Changing package metadata does not rebuild or validate an existing portable archive.

See the repository [README](../README.md), [CHANGELOG](../CHANGELOG.md),
[API contracts](../docs/crypto-research-api.md) and
[execution plan](../docs/upgrade-maintenance-execution-20261022.md) for current scope.
