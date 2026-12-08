"""Print weekly buying zones from completed daily index candles in a CSV."""

import argparse
import csv
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from weekly_buying_zone import Candle, NSE_TIMEZONE, TimedCandle, find_weekly_buying_zones


PRICE_COLUMNS = ("open", "high", "low", "close")
DailyCandles = dict[date, Candle | None]
SessionWeeks = dict[date, set[date]]


@dataclass(frozen=True)
class CoverageIssue:
    monday: date
    opening: bool
    reason: str
    calendar_available: bool


def parse_date(value: str) -> date:
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Invalid date {value!r}. Use a format such as 19 Nov 2026 or 2026-11-19.")


def price_text(value: str) -> str:
    if "," in value:
        if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?", value):
            raise ValueError(f"Invalid thousands separators in price {value!r}")
        return value.replace(",", "")
    return value


def csv_rows(path: Path, required: set[str]) -> Iterator[tuple[int, dict[str, str | None]]]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, skipinitialspace=True, strict=True)
        headers = [name.strip().lower() for name in reader.fieldnames or []]
        if missing := required.difference(headers):
            raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
        if len(headers) != len(set(headers)):
            raise ValueError("Duplicate CSV column names")
        reader.fieldnames = headers
        for row in reader:
            if None in row:
                raise ValueError(f"{path.name}, line {reader.line_num}: Check for unquoted commas")
            yield reader.line_num, row


def read_daily(path: Path) -> dict[str, DailyCandles]:
    indices: dict[str, DailyCandles] = {}
    for line, row in csv_rows(path, {"index name", "date", *PRICE_COLUMNS}):
        try:
            name = (row["index name"] or "").strip()
            if not name:
                raise ValueError("Missing index name")
            day = parse_date((row["date"] or "").strip())
            daily = indices.setdefault(name, {})
            if day in daily:
                raise ValueError(f"Duplicate daily candle for {name} on {day}")
        except ValueError as exc:
            raise ValueError(f"{path.name}, line {line}: {exc}") from exc

        try:
            daily[day] = Candle(*(price_text((row[key] or "").strip()) for key in PRICE_COLUMNS))
        except ValueError:
            # Keep the dated row so an invalid OHLC cannot move the opening week.
            daily[day] = None
    if not indices:
        raise ValueError("CSV contains no daily candles")
    return indices


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def read_session_calendar(path: Path) -> dict[str, SessionWeeks]:
    """Read one row per covered instrument/week. A blank cell lists no expected sessions."""
    calendars: dict[str, SessionWeeks] = {}
    required = {"index name", "week start", "expected sessions"}
    for line, row in csv_rows(path, required):
        try:
            raw_name = row["index name"]
            raw_monday = row["week start"]
            raw_sessions = row["expected sessions"]
            if raw_name is None or raw_monday is None or raw_sessions is None:
                raise ValueError("Calendar row must include all three fields")
            name = raw_name.strip()
            if not name:
                raise ValueError("Missing index name")
            monday = parse_date(raw_monday.strip())
            if monday.weekday() != 0:
                raise ValueError(f"Week start {monday} must be a Monday")
            sessions = [parse_date(value) for value in raw_sessions.split()]
            if any(week_start(day) != monday for day in sessions):
                raise ValueError(f"All sessions must belong to the week of {monday}")
            if len(sessions) != len(set(sessions)):
                raise ValueError(f"Duplicate expected session for {name} in week {monday}")
            weeks = calendars.setdefault(name, {})
            if monday in weeks:
                raise ValueError(f"Duplicate calendar week for {name} on {monday}")
            weeks[monday] = set(sessions)
        except ValueError as exc:
            raise ValueError(f"{path.name}, line {line}: {exc}") from exc
    return calendars


def timed_candle(candle: Candle, first_day: date, last_day: date) -> TimedCandle:
    # CSV dates represent finished sessions. Day bounds are availability markers.
    return TimedCandle(
        candle,
        datetime.combine(first_day, time.min, NSE_TIMEZONE),
        datetime.combine(last_day, time.max, NSE_TIMEZONE),
    )


def format_dates(days: set[date]) -> str:
    return ", ".join(day.isoformat() for day in sorted(days))


def checked_history(
    daily: DailyCandles, assessment: date, calendar: SessionWeeks
) -> tuple[list[list[TimedCandle]], list[CoverageIssue]]:
    """Aggregate verified weeks and keep a separate segment on each side of a break."""
    segments: list[list[TimedCandle]] = [[]]
    issues: list[CoverageIssue] = []
    valid_daily = {day: candle for day, candle in daily.items() if candle is not None}
    invalid_dates = daily.keys() - valid_daily.keys()
    observed_days: dict[date, list[date]] = {}
    for day in sorted(valid_daily):
        observed_days.setdefault(week_start(day), []).append(day)

    opening = week_start(min(daily))
    historical_weeks = (week_start(assessment) - opening).days // 7
    for offset in range(historical_weeks):
        monday = opening + timedelta(weeks=offset)
        expected = calendar.get(monday)
        missing = expected - daily.keys() if expected is not None else set()
        invalid = expected & invalid_dates if expected is not None else set()
        if expected is None or missing or invalid:
            reasons = []
            if expected is None:
                reasons.append("Session calendar unavailable")
            if missing:
                reasons.append(f"Missing daily rows for {format_dates(missing)}")
            if invalid:
                reasons.append(f"Invalid daily OHLC for {format_dates(invalid)}")
            issues.append(CoverageIssue(monday, offset == 0, ". ".join(reasons), expected is not None))
            if offset != 0:
                segments.append([])
            continue
        # The calendar verifies coverage. Valid dated rows also capture special sessions.
        if days := observed_days.get(monday):
            candles = [valid_daily[day] for day in days]
            segments[-1].append(timed_candle(
                Candle(candles[0].open, max(c.high for c in candles),
                       min(c.low for c in candles), candles[-1].close),
                days[0], days[-1],
            ))
    return segments, issues


def report(
    name: str,
    daily: DailyCandles,
    assessment: date,
    calendar: SessionWeeks | None = None,
    *,
    show_weekly: bool = False,
) -> None:
    print(f"{name} | {assessment} (end of day, IST)")
    segments, issues = checked_history(daily, assessment, calendar or {})
    for issue in issues:
        if issue.opening:
            label = "Excluded opening week"
        else:
            label = "Data gap" if issue.calendar_available else "Unverified historical week"
        print(f"{name} | {label} {issue.monday} | {issue.reason}")

    if show_weekly:
        print("Verified historical weekly candles (IST)")
        for number, segment in enumerate(segments, start=1):
            for bar in segment:
                first, last = bar.starts_at.date(), bar.ends_at.date()
                candle = bar.candle
                print(f"  Week {week_start(first)} | Segment {number} | {first} to {last} | "
                      f"O {candle.open} H {candle.high} L {candle.low} C {candle.close}")

    assessment_week = week_start(assessment)
    current_days = [
        timed_candle(candle, day, day)
        for day, candle in sorted(daily.items())
        if assessment_week <= day <= assessment and candle is not None
    ]
    if not current_days:
        print("No valid daily observations through this assessment in the current week.")
        return
    weekly = segments[-1]
    as_of = datetime.combine(assessment, time.max, NSE_TIMEZONE)
    zones = find_weekly_buying_zones(weekly, current_days, as_of=as_of)
    anchor = min(bar.candle.low for bar in current_days)
    zone_label = "Valid zones"
    if len(segments) > 1:
        print(f"{name} | Scan reached coverage break at week {issues[-1].monday}. "
              "Results cover only the newer verified segment; older history before the break is not searched.")
        zone_label = "Provisional zones"
    print(f"Week-to-date low {anchor} | Prior weeks {len(weekly)} | {zone_label} {len(zones)}")
    for zone in zones:
        print(f"  {zone.pattern}  {zone.lower} to {zone.upper}  | "
              f"leg-in {zone.left_leg.starts_at.date()}  | "
              f"bases {zone.base[0].starts_at.date()} to {zone.base[-1].ends_at.date()}  | "
              f"leg-out {zone.right_leg.starts_at.date()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--calendar", type=Path,
                        help="Expected sessions CSV with Index Name, Week Start, and Expected Sessions")
    parser.add_argument("--as-of", help="Trading date such as 2026-11-19 (default: latest date per index)")
    parser.add_argument("--show-weekly", action="store_true",
                        help="Show verified historical weekly OHLC and session dates")
    args = parser.parse_args()
    try:
        assessment = parse_date(args.as_of) if args.as_of else None
        indices = read_daily(args.csv_file)
        calendars = read_session_calendar(args.calendar) if args.calendar else {}
        for name, daily in sorted(indices.items()):
            report(name, daily, assessment or max(daily), calendars.get(name),
                   show_weekly=args.show_weekly)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
