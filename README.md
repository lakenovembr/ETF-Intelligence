# ETF Intelligence

A Codex research skill for US-listed, non-leveraged equity index ETFs. It ranks dated ETF observations, builds opposing research cases, retains each model recommendation and evaluates both 5- and 10-session outcomes. Python 3.10+ with IANA timezone data is sufficient. No Python dependencies or model API keys are required.

## Start a scheduled or intraday check

The intraday workflow adds verified holdings, current marks, eleven transparent score components, event exposure, role-specific briefs, five outcome horizons and Telegram receipts. The original close-based pilot and archived event format remain available below. The operations guide contains the exact setup, data contracts, scheduling windows, smoke test and delivery checks. [Operations and activation](OPERATIONS.md)

## Invoke in Codex

Open this repository as the project and start a new session or reload skills. Select **etf-intelligence** in the skill picker or invoke it explicitly. The skill and its small analytical CLI live together under [.agents/skills/etf-intelligence](.agents/skills/etf-intelligence/SKILL.md). Include the [thesis-review skill](.agents/skills/etf-thesis-review/SKILL.md) when reusing the project skills elsewhere.

> Use $etf-intelligence to screen my rights-reviewed packet at the most recent completed US session. Use the private analytical ledger path I supply, cite each observation, and report data gaps. For the top candidates use independent bull and bear reviewers when available, save the adjudication, and evaluate outstanding recommendations.

For historical work give the exchange session, the research packet path and the private database path. For validation also give the development end, holdout start and evaluation end. To exercise the complete deterministic workflow without accounts or network access, run the following in the project directory. The directory created by mktemp is for a disposable synthetic demo. Choose private durable storage for real research.

```sh
runner=.agents/skills/etf-intelligence/scripts/etf.py
demo_dir=$(mktemp -d)
python tests/synthetic.py > "$demo_dir/fiction.json"
python "$runner" screen --packet "$demo_dir/fiction.json" --day 2024-02-20 --db "$demo_dir/memory.sqlite"
python "$runner" evaluate --packet "$demo_dir/fiction.json" --through 2024-05-28 --db "$demo_dir/memory.sqlite"
python "$runner" learn --mode synthetic --db "$demo_dir/memory.sqlite"
python "$runner" history --kind recommendation --db "$demo_dir/memory.sqlite"
python "$runner" backtest --packet "$demo_dir/fiction.json" --train-end 2024-03-08 --holdout-start 2024-04-19 --through 2024-05-28 --db "$demo_dir/memory.sqlite"
python -m unittest discover -s tests -v
```

## Input contract

Supply one UTF-8 JSON packet. The [synthetic generator](tests/synthetic.py) is an executable schema example. Its fictional weekday calendar deliberately makes no representation about actual exchange holidays. Prepare real imports outside Git. The importer expects a trusted complete exchange calendar and a curated point-in-time membership archive. A feed assembled from current tickers cannot establish survivorship-free history.

| Field | Meaning |
|---|---|
| mode, membership, usage_reviewed | Use synthetic or research, and dated or current-only. Research requires a true usage_reviewed flag after checking the provider terms. It is an operator attestation. Backtesting requires dated membership. |
| sources, calendar_source | Map source IDs to HTTPS citation URL and usage basis. Reference the calendar provider by source ID. Supply stable URLs without tokens. Keep study versions and raw snapshots in private storage so bar hashes can be reproduced. |
| calendar | Ordered session and actual close timestamp with timezone. Include early closes, omit closures/holidays and cover the full requested period. Cutoff is two hours after each actual close. Every screen requires 22 consecutive supplied sessions including its decision day. |
| funds | Dated symbol, stable fund_id, effective, known_at, optional exclusive end date, source, country (US listing), currency, sector, type, mandate, integer leverage target, inverse, single_stock, derivative_strategy and benchmark. Include historically inactive funds and verified sector benchmark tickers. Add dated issuer evidence for fees, mandate, exposures and holdings if used in qualitative review. |
| bars | One finalized raw OHLCV per symbol/session, including SPY and every reference fund. Supply source, known_at, split (new shares per old share, 1 when unchanged), dividend (per current share on ex-date, 0 when none). No adjusted close in raw OHLC. Corrections require a new input snapshot. Missing bars invalidate the affected calculation. |
| events | A list of dated macro, news, catalyst or sentiment items with id, kind, scope, factual summary, published_at, known_at and source. Use a distinct source ID per cited document where feasible. Supply issuer/regulatory items or permitted feeds. Preserve full timestamps, deduplicate syndicated items at ingestion and disclose coverage. |

Use a stable universe per study. Packet metadata must reflect when information was available. A present-day download with a historical observation date alone cannot establish a point-in-time vintage. Calendar omissions, incorrectly attested mandates, feed completeness and redistribution rights require upstream checks. Missing optional news or fundamental data leaves the qualitative section incomplete.

For current financial news, run `python .agents/skills/etf-intelligence/scripts/etf.py fed-news`. This reads the official Federal Reserve press RSS, returns dated and deduplicated headline/citation fragments from the last ten days, and sets first-seen time to retrieval. Merge the sources and events into a private packet before the decision cutoff. The source covers Federal Reserve releases only. On November 30 the adapter returned three dated items, including the November 24 release of discount rate meeting minutes. An item first retrieved after the close cutoff is eligible for a later session. [Federal Reserve feed](https://www.federalreserve.gov/feeds/press_all.xml)

## Screening, review and memory

The baseline ranks trend-positive, liquid funds on 5- and 20-session relative returns versus the designated benchmark and 20-session returns versus SPY. Equal-weight percentile ranks handle ties, then symbol breaks final ties. The liquidity floor is USD 1 million average daily traded value. Sector averages describe the supplied eligible funds. The report includes a five-session reversion measure, volume ratio, annualized daily volatility, regime transition and normalized 14-session true range. Stop/target scenarios use 1.5 and 3 times that range from the reference close. A gap at the next open changes the actual risk/reward. The simulator evaluates time exits.

Screen commits a frozen research run and all model candidates together. A reviewer then invokes the following command using the returned run ID and an external JSON file.

```sh
python "$runner" review --db "$demo_dir/memory.sqlite" --run synthetic/pilot-1/2024-02-20 --file /path/to/private/review.json
```

Supply symbol, method (isolated or sequential), decision (candidate, watch or veto) and objects bull, bear and arbiter. Each object needs argument, invalidation and a citations array of source IDs from the original run. Every review, including a veto, links back to the model signal for subsequent evaluation. Database events retain the original UTC recording time and logical market cutoff. Inspect strategy, run, recommendation, review, outcome, lesson or validation via history. Identical replays are idempotent. A changed payload with an existing identity fails and rolls back the transaction. Corrections cannot silently replace outcomes. A ledger belongs to one universe/study, with synthetic and research records isolated by namespace.

SQLite is persistent at the user-selected file path and is restricted to owner access. Choose an encrypted private volume, keep backups and test restoration. SQLite itself provides no encryption here. A person with filesystem control can modify the database outside this application. The analytical schema requires no actual trading records. Keep personal financial records in a separate private system. Never pass them as free-text evidence.

## Evaluation and strategy governance

Evaluate reads every stored model candidate through a completed session. Entry is next-session open. Exit is the fifth or tenth holding-session close inclusive. Returns include applicable split and distribution adjustments after entry, and a baseline 20 bps round-trip cost. Benchmark excess compares net candidate return with gross SPY for the same interval. Learn groups resolved signals by horizon and original regime, counts absolute and benchmark hits, shows win/miss examples and risk-scaled results, and records proposals as hypotheses. Maturities beyond the cutoff stay pending. Missing data or closures are reported separately and must be reconciled before interpreting aggregate results.

Backtest rolls the frozen rule through shared calendar dates in development, validation and final holdout intervals. All labels must mature within their interval. One intervening session separates folds. Primary endpoint is five sessions. The ten-session purge applies at all boundaries. Outputs include equal-weight eligible, momentum and broad-market comparisons, completion counts and separate daily marked portfolio results with finite cash and staggered long-only sleeves. Daily Sharpe assumes a zero risk-free rate and 252 sessions/year. Overlapping candidate hit rates are descriptive. These are fixed-rule chronological tests. There is no fitted model, optimization or statistically independent sample for every overlapping position. Holdout reuse invalidates its interpretation. Use separate prospective records to evaluate qualitative reviews. [Operating and promotion rules](AGENTS.md)

For a proposed parameter change, pass an external JSON file to backtest with `--candidate`. For example, `{"version":"experiment-rs20-01","min_relative20":0.01}` tests a 1 percentage point minimum 20-session benchmark excess. Supported overrides are min_relative20, round_trip_bps and dollar_volume. Archive results with `--db`; a version cannot be rebound to different parameters. Candidate files have no effect on daily screening. Keep the trial log across runs and reserve an unopened final period until development choices are frozen.

## Verified observations and cloud feasibility

On November 30, 2026, the Treasury adapter retrieved that day's US 2-year yield of **4.74%** and 10-year yield of **4.93%**. The observed 10y–2y slope was **+19 basis points**. Reproduce with the command below. The endpoint returns the currently published series for the requested month. It does not guarantee the original release vintage. [Official Treasury feed](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=202611)

```sh
python .agents/skills/etf-intelligence/scripts/etf.py treasury --day 2026-11-30
```

The issuer's IVV Key Facts displayed a **$731.90 closing price for November 27, 2026** when inspected November 30. The page dated other fields November 30. Applying that newer date to the closing price would give the screen a stale input. A single verified close and a yield curve cannot supply the required adjusted history, benchmark panel and dated eligible universe. The live demonstration therefore abstained from ranking. Systematic collection or redistribution of issuer page data requires a separate use review. [iShares Core S&P 500 ETF](https://www.ishares.com/us/products/239726/ishares-core-sp-500-etf)

Desktop scheduled tasks that need local project files require the computer and app to remain on. Web scheduled tasks can use the skills and connected tools available to the chat without directly accessing a local folder. Their documented behavior does not retain a worktree between runs. A paid model API is unnecessary for this implementation. Subscription access alone does not supply a durable private database or establish a writable storage connector. This session verified local cross-process SQLite persistence. A one-off scheduled cloud task read the original synthetic nonce and committed a marker in the inherited instance. Both were readable after reconnect. Replacement-host recovery and production Telegram delivery require a live acceptance check. [OpenAI scheduling documentation](https://developers.openai.com/codex/app/automations/)

Before unattended operation, select an authorized private durable store with transactional writes or safe single-writer synchronization. Give the hosted task a reviewed skill and least-privilege access. With the computer off, run two separately scheduled synthetic tasks: the first writes a unique event, the second reads it, verifies its exact hash, retries the same event and appends an outcome. Restore from backup and confirm history and delivery. Phase 2 used local checks. See the operations guide for the subsequent gated cloud schedule and GitHub Actions fallback.

## Remaining release gates

Qualify an automated ETF OHLCV/corporate-actions feed, historical membership including delistings, permitted financial news, point-in-time issuer fundamentals and an exchange calendar. Pilot on archived real observations and compare costs, liquidity and results against an untouched forward period. Add cost and delayed-entry sensitivity, block-resampled uncertainty, sector exposure caps and lifecycle reconciliation before interpreting a backtest as investable. The present release supports imported evidence, hosted-session reasoning and manual invocation. It does not claim a validated strategy edge. [Architecture](ARCHITECTURE.md) · [Source audit](RESEARCH.md) · [Attribution](notices/README.md)
