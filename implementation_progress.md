# Implementation progress

The weekly buying-zone detector returns the refined list of zones for one instrument at a given assessment time. The local daily CSV runner verifies historical session coverage before aggregating weekly candles and preserves breaks in candle adjacency. The FYERS adapter and the backtester are pending. [Strategy specification](strategy_spec.md)

## Implemented

- `Candle` validates OHLC prices and stores them as decimals. Classification compares twice the body with the full range using exact fractions. A body exactly half the range counts as a base at any caller precision.
- `TimedCandle` normalizes timezone-aware timestamps to Indian Standard Time. The detector uses Monday-based weeks and anchors the search at the current week's lowest observed price through the assessment time. An assessment inside a bar requires finer observations or a partial candle captured by that time.
- The backward search reaches any candle with `low <= line_price`, covering wick touches, exact high or low matches, and the preceding candle below a gap-up (`high < line_price`), while skipping candles strictly above the line (`low > line_price`). The marked zone spans the lowest base wick low through the highest base body top. Each result records these boundaries, the initial search price, the pattern, and its source candles.
- For both DBR and RBR, the leg-out close must exceed the highest body top across the complete base run. A close at or below that price fails even when the leg-out wick extends above it.
- For a rejected pattern, the search uses the lowest wick low across the leg-in, base run, and leg-out as its next line. It resumes on the candle immediately before the rejected pattern's leg-in.
- `find_weekly_buying_zones` takes one instrument's weekly history, lower-timeframe observations, and assessment timestamp. It returns the valid `BuyingZone` entries in search order, or an empty list when there is no qualifying zone. `find_weekly_buying_zone` returns the first qualifying candidate before overlap refinement, or `None`. Both use the same assessment-time cutoff and qualifying search. [Weekly detector](weekly_buying_zone.py)
- Refinement compares the active candidate with the next qualifying older zone. A shared endpoint counts as overlap. The lower marked edge wins, and an equal marked edge favors the older zone. The search resumes at the survivor's full-pattern low, strictly before the older pattern just examined.
- A disjoint comparison saves the active zone and promotes the older zone. Saved zones stay in the list even if a later addition overlaps them. The final active zone is appended once when history runs out. [Weekly refinement rules](strategy_spec.md#refining-the-weekly-zone)

## Verification

The detector, CSV runner, and tests use the Python standard library. All 34 tests passed. Run them from the project root with `python -B -m unittest discover -s tests -v`.

- The detector tests cover backward search, wick touches, multi-candle bases, rejected patterns, overlap decisions, insufficient history, and assessment-time cutoffs for both public functions. [Detector tests](tests/test_weekly_buying_zone.py)
- The audit tests cover classification around the 50% threshold, reduced decimal precision, rejected patterns inserted at different search positions, and partial-bar observations. [Audit tests](tests/test_weekly_zone_audit.py)
- The CSV tests cover opening-week exclusions, listed and unlisted special sessions, partial and whole missing weeks, restored data, price gaps, and assessment-time cutoffs. The Sunday example checks the Friday and Sunday anchor lows and the completed week's OHLC. The command entry point is tested with per-instrument calendars, invalid OHLC, and the weekly display flag. [CSV runner tests](tests/test_run_weekly_csv.py)

## CSV history coverage requirements

These are agreed requirements for the daily CSV runner. Apply them separately to each instrument, using Monday-based weeks in Indian Standard Time. For a completed historical week, compare the dates present in the CSV with the expected trading sessions for that instrument and week. The calendar must account for exchange holidays and special sessions. A count of five rows or the presence of a Monday row alone cannot establish completeness.

### 1. Exclude an unverified opening week

- “Opening week” means the calendar week containing the **oldest daily row for that instrument**, even when the file is sorted newest first. Before admitting that week to the historical pattern search, confirm that every expected trading session has a valid daily OHLC row.
- If all expected sessions are present, aggregate the week normally. If any expected session is missing, or the expected sessions cannot be established, omit the entire opening week from weekly history. Its rows cannot supply a leg-in, a base, a leg-out, or a price-line intersection. Continue with the subsequent available history.
- Report the instrument, the Monday identifying the excluded week, and the reason. List the missing dates when known. Distinguish missing rows from an unavailable calendar.
- **Acceptance examples.** If Monday through Friday traded and the export begins on Friday, omit that week. If Monday was a holiday and the export contains every Tuesday-through-Friday session, retain it. Apply this full-week check to historical pattern candles. The assessment week's anchor still uses only observations available through the assessment time.

### 2. Flag missing data and preserve candle adjacency

Here a **data gap** means an expected trading session is absent from the input. A **price gap** can occur even when every candle is present. Candles from consecutive trading weeks remain consecutive across a price gap. In the backward search, a candle strictly above the line (`low > line_price`) is skipped with the line unchanged, whereas a candle strictly below the line (`high < line_price`, after a gap up) counts as reached so lower history is not skipped over.

- Check the **intervening weeks**, including weeks with zero CSV rows. If a historical week between the opening week and the assessment week lacks one or more expected sessions, flag the affected instrument, week, and missing dates. Treat the affected week as a break in the weekly candle sequence. This includes a whole missing trading week and a partially recorded trading week. A scheduled closure by itself is not a data gap.
- Preserve the location of the break when passing history to the search. Simply dropping the incomplete week and joining the remaining rows would recreate the problem. Use only complete historical weeks for pattern candles. The leg-in, every consecutive base, and the leg-out of any accepted DBR or RBR must all lie on the same side of every flagged break. Never fill missing OHLC from a neighboring candle.
- **Acceptance example.** Given Week 1 = D, Week 2 = B, Week 3 = missing trading week, and Week 4 = R, report the Week 3 gap and reject the apparent Week 1–2–4 DBR. The same applies if the break falls between two bases or between the leg-in and the first base. If Week 3 data is later restored, reevaluate using its actual candle.
- **Agreed search behavior at a break.** Stop the backward scan at the coverage break—never resume into older history past a missing or unverified week, because the unknown candle could have altered the horizontal search line or replaced an overlapping zone. In the CSV runner, report the break and label any zones found in the newer verified segment as provisional. In the future backtester and live trading, fail closed (skip trading the affected instrument until coverage is complete).

## Running the coverage checks

Pass a calendar CSV with columns `Index Name`, `Week Start`, and `Expected Sessions`. Use the instrument name from the daily CSV and one row per covered Monday-based week. List the expected session dates separated by spaces, preferably in ISO date format. Include known special sessions and omit holidays. A blank `Expected Sessions` cell means the calendar lists no scheduled sessions. An absent week or instrument means its calendar is unavailable. The calendar must come from a session schedule that covers the instrument and period being assessed.

    python -B run_weekly_csv.py daily.csv --calendar sessions.csv --as-of 2026-01-12 --show-weekly

Use `--show-weekly` to print each verified historical week’s Monday, coverage segment, observed session date range, and OHLC. For a TradingView comparison, use the same instrument, assessment date, and price adjustment settings. Compare the weekly OHLC first, then the reported zone boundaries and pattern dates.

The runner reports missing dates, invalid OHLC dates, and unavailable calendars by instrument and week. It preserves each break between consecutive segments of verified weeks. When a scan reaches a break, it stops there, shows the break's Monday, and labels any zones in the newer verified segment as provisional. The assessment week's low uses valid daily observations through the assessment date. [CSV runner](run_weekly_csv.py)

A command-line smoke test with synthetic daily and calendar CSVs included an unlisted Sunday in the reported weekly OHLC and returned the expected DBR zone. The local NIFTY 50 export was smoke-tested without a supplied calendar. It reported the unavailable coverage and still computed the assessment week's observed low. Validation against an authoritative calendar remains pending.

## Assessment-week low and special sessions

**Current behavior, confirmed.** Start the end-of-day search at the lowest valid daily low observed for the instrument from Monday through the assessment date, inclusive, in IST. On Wednesday, use the available Monday–Wednesday rows. If Tuesday is missing or invalid, use the valid Monday and Wednesday lows. If there are no valid rows in that window, there is no starting price for that assessment.

**Historical aggregation implemented.** A valid dated OHLC row confirms a session for that instrument on any day, including a Saturday, Sunday, or scheduled holiday. Once a completed historical week passes its calendar coverage checks, the runner aggregates all its valid daily rows in date order, counting each date once. This includes valid rows during a week the calendar lists as closed. A special session cannot substitute for a missing expected session or establish that a week with no calendar is complete.

**Acceptance example.** If the low through Friday was 115 and an unlisted Sunday session has a low of 96, Friday's assessment uses 115 and Sunday's uses 96. Once that week enters history, its low is 96 and its close is Sunday's close.

## Next tasks

1. Validate weekly candles and marked zones against TradingView using sample data for NSE stocks and indices with a matching session calendar. After sample validation, verify FYERS history coverage, timestamp conventions, and price adjustments across timeframes, then build the FYERS adapter.
2. Define how weekly zones filter daily and hourly setups. Agree on buy confirmations, entry timing, exits, position sizing, and the separate selling strategy.
3. Build replay so each decision sees only observations available at its timestamp. Define how the simulator handles gaps, costs, and intrabar event order, then track fills and positions in the portfolio.
4. Record the candles behind each decision, simulated fills, and performance. Evaluate the agreed rules on chronological out-of-sample data. [Backtester architecture](strategy_spec.md#backtester-architecture)
