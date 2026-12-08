import csv
import sys
from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from run_weekly_csv import checked_history, main, report
from weekly_buying_zone import Candle


FIRST_MONDAY = date(2026, 1, 5)
DROP = Candle(110, 112, 98, 99)
BASE = Candle(103, 107, 99, 102)
RALLY = Candle(104, 119, 103, 117)
CURRENT = Candle(115, 116, 115, 115)


def session(week, weekday=0):
    return FIRST_MONDAY + timedelta(weeks=week, days=weekday)


def history(weekly_candles):
    calendar = {
        session(week): {session(week, weekday) for weekday in range(5)}
        for week in range(len(weekly_candles))
    }
    daily = {}
    for week, candle in enumerate(weekly_candles):
        if candle is not None:
            daily.update(dict.fromkeys(calendar[session(week)], candle))
    daily[session(len(weekly_candles))] = CURRENT
    return daily, calendar


def render_report(daily, calendar, assessment, name="Test Index"):
    output = StringIO()
    with redirect_stdout(output):
        report(name, daily, assessment, calendar)
    return output.getvalue()


class WeeklyCsvTests(TestCase):
    def test_friday_only_opening_week_is_excluded_even_in_reverse_order(self):
        daily, calendar = history([DROP, BASE, RALLY])
        for weekday in range(4):
            del daily[session(0, weekday)]
        daily = dict(sorted(daily.items(), reverse=True))

        output = render_report(daily, calendar, session(3))

        self.assertIn("Test Index | Excluded opening week 2026-01-05", output)
        self.assertIn("Missing daily rows for 2026-01-05, 2026-01-06, 2026-01-07, 2026-01-08", output)
        self.assertIn("Prior weeks 2 | Valid zones 0", output)

    def test_short_opening_week_closure_and_special_session_follow_calendar(self):
        daily, calendar = history([DROP, None, BASE, RALLY])
        del daily[session(0)]
        calendar[session(0)].remove(session(0))  # Monday holiday.
        calendar[session(1)].clear()  # Confirmed week with no sessions.
        saturday = session(2, 5)
        calendar[session(2)].add(saturday)
        daily[saturday] = Candle(103, 108, 97, 102)

        segments, issues = checked_history(daily, session(4), calendar)
        output = render_report(daily, calendar, session(4))

        self.assertEqual(issues, [])
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0][0].starts_at.date(), session(0, 1))
        self.assertEqual(segments[0][1].ends_at.date(), saturday)
        self.assertIn("Prior weeks 3 | Valid zones 1", output)
        self.assertIn("DBR  97 to 103", output)

        del daily[saturday]
        output = render_report(daily, calendar, session(4))
        self.assertIn("Data gap 2026-01-19 | Missing daily rows for 2026-01-24", output)
        self.assertIn("Provisional zones 0", output)

    def test_unavailable_opening_calendar_excludes_it_and_later_history_is_used(self):
        daily, calendar = history([DROP, DROP, BASE, RALLY])
        del calendar[session(0)]

        output = render_report(daily, calendar, session(4))

        self.assertIn("Excluded opening week 2026-01-05 | Session calendar unavailable", output)
        self.assertIn("Prior weeks 3 | Valid zones 1", output)

    def test_missing_entire_week_cannot_join_any_parts_of_a_pattern(self):
        for bars, missing_week in (
            ([DROP, BASE, None, RALLY], 2),
            ([DROP, BASE, None, BASE, RALLY], 2),
            ([DROP, None, BASE, RALLY], 1),
        ):
            with self.subTest(bars=bars):
                daily, calendar = history(bars)
                assessment = session(len(bars))
                monday = session(missing_week)
                output = render_report(daily, calendar, assessment)
                self.assertIn(f"Test Index | Data gap {monday} | Missing daily rows", output)
                self.assertIn(f"Scan reached coverage break at week {monday}", output)
                self.assertIn("Provisional zones 0", output)
                segments, _ = checked_history(daily, assessment, calendar)
                self.assertEqual([len(segment) for segment in segments],
                                 [missing_week, len(bars) - missing_week - 1])

                daily.update(dict.fromkeys(calendar[monday], BASE))
                self.assertIn("Valid zones 1", render_report(daily, calendar, assessment))

    def test_partial_and_unverified_internal_weeks_are_reported_separately(self):
        daily, calendar = history([DROP, BASE, BASE, RALLY])
        del daily[session(1, 2)]
        del calendar[session(2)]

        output = render_report(daily, calendar, session(4))

        self.assertIn("Data gap 2026-01-12 | Missing daily rows for 2026-01-14", output)
        self.assertIn("Unverified historical week 2026-01-19 | Session calendar unavailable", output)
        self.assertIn("Scan reached coverage break at week 2026-01-19", output)
        self.assertIn("Prior weeks 1 | Provisional zones 0", output)

    def test_newer_complete_pattern_is_provisional_when_scan_reaches_a_gap(self):
        daily, calendar = history([DROP, BASE, RALLY, None, DROP, BASE, RALLY])

        output = render_report(daily, calendar, session(7))

        self.assertIn("Scan reached coverage break at week 2026-01-26", output)
        self.assertIn("Prior weeks 3 | Provisional zones 1", output)
        self.assertIn("leg-out 2026-02-16", output)
        self.assertNotIn("leg-out 2026-01-19", output)

    def test_price_jump_skips_higher_candle_reaches_lower_gap_and_ignores_future_days(self):
        above_line = Candle(120, 125, 118, 124)
        daily, calendar = history([DROP, BASE, RALLY, above_line])
        daily[session(4, 3)] = Candle(80, 82, 79, 81)

        output = render_report(daily, calendar, session(4, 2))

        self.assertIn("Week-to-date low 115 | Prior weeks 4 | Valid zones 1", output)
        self.assertIn("leg-out 2026-01-19", output)

        # After a gap up, the lower candle is reached and drops the line to 89.
        below_line = Candle(90, 99, 89, 98)
        daily_gap_up, calendar_gap_up = history([DROP, BASE, RALLY, below_line])
        output_gap_up = render_report(daily_gap_up, calendar_gap_up, session(4))
        self.assertIn("Week-to-date low 115 | Prior weeks 4 | Valid zones 0", output_gap_up)

    def test_unlisted_sunday_changes_anchor_only_when_observed_then_enters_history(self):
        daily, calendar = history([CURRENT])
        friday = session(0, 4)
        sunday = session(0, 6)
        monday = session(1)
        daily[sunday] = Candle(115, 120, 96, 110)
        daily = dict(sorted(daily.items(), reverse=True))

        self.assertIn("Week-to-date low 115 | Prior weeks 0",
                      render_report(daily, calendar, friday))
        self.assertIn("Week-to-date low 96 | Prior weeks 0",
                      render_report(daily, calendar, sunday))
        segments, issues = checked_history(daily, monday, calendar)
        self.assertEqual(issues, [])
        self.assertEqual(len(segments[0]), 1)
        bar = segments[0][0]
        self.assertEqual(bar.candle, Candle(115, 120, 96, 110))
        self.assertEqual(bar.ends_at.date(), sunday)
        self.assertIn("Week-to-date low 115 | Prior weeks 1",
                      render_report(daily, calendar, monday))

    def test_unlisted_holiday_and_closed_week_sessions_enter_verified_history(self):
        daily, calendar = history([BASE, None])
        holiday = session(0, 1)
        saturday = session(1, 5)
        calendar[session(0)].remove(holiday)
        calendar[session(1)].clear()
        daily[holiday] = Candle(100, 112, 95, 110)
        daily[saturday] = Candle(99, 108, 97, 105)
        daily[session(1, 6)] = None  # Invalid unscheduled row.

        segments, issues = checked_history(daily, session(2), calendar)

        self.assertEqual(issues, [])
        self.assertEqual(len(segments), 1)
        self.assertEqual([bar.candle for bar in segments[0]],
                         [Candle(103, 112, 95, 102), daily[saturday]])
        self.assertEqual(segments[0][1].starts_at.date(), saturday)
        self.assertEqual(segments[0][1].ends_at.date(), saturday)

    def test_unlisted_session_cannot_verify_incomplete_or_unknown_coverage(self):
        for first_week in (True, False):
            for unknown in (False, True):
                with self.subTest(first_week=first_week, unknown=unknown):
                    week = 0 if first_week else 1
                    daily, calendar = history([DROP, BASE, RALLY])
                    friday = session(week, 4)
                    daily[session(week, 6)] = Candle(101, 113, 96, 112)
                    if unknown:
                        del calendar[session(week)]
                        reason = "Session calendar unavailable"
                    else:
                        del daily[friday]
                        reason = f"Missing daily rows for {friday}"

                    output = render_report(daily, calendar, session(3))
                    label = "Excluded opening week" if first_week else (
                        "Unverified historical week" if unknown else "Data gap"
                    )
                    self.assertIn(f"{label} {session(week)} | {reason}", output)
                    self.assertIn("Prior weeks 2 | Valid zones 0" if first_week
                                  else "Prior weeks 1 | Provisional zones 0", output)

    def test_assessment_anchor_uses_available_valid_rows_only(self):
        monday, tuesday, wednesday = (session(0, weekday) for weekday in range(3))
        daily = {monday: CURRENT, wednesday: Candle(111, 112, 110, 111)}
        self.assertIn("Week-to-date low 110", render_report(daily, {}, wednesday))

        daily[tuesday] = None
        self.assertIn("Week-to-date low 110", render_report(daily, {}, wednesday))
        self.assertIn("No valid daily observations", render_report({tuesday: None}, {}, tuesday))

    def test_cli_checks_each_instrument_and_rejects_invalid_opening_ohlc(self):
        daily_file = StringIO()
        writer = csv.writer(daily_file)
        writer.writerow(["Index Name", "Date", "Open", "High", "Low", "Close"])
        for name in ("Complete", "Invalid", "Unverified"):
            writer.writerow([name, "12 Jan 2026", 115, 116, 115, 115])
            for weekday in reversed(range(1, 5)):
                low = 101 if name == "Invalid" and weekday == 1 else 98
                writer.writerow([name, session(0, weekday), 100, 112, low, 109])
        daily_file.seek(0)

        calendar_file = StringIO()
        writer = csv.writer(calendar_file)
        writer.writerow(["Index Name", "Week Start", "Expected Sessions"])
        dates = " ".join(str(session(0, weekday)) for weekday in range(1, 5))
        for name in ("Complete", "Invalid"):
            writer.writerow([name, session(0), dates])
        calendar_file.seek(0)

        argv = ["run_weekly_csv.py", "daily.csv", "--calendar", "sessions.csv", "--show-weekly"]
        output = StringIO()
        with (
            patch.object(Path, "open", side_effect=[daily_file, calendar_file]),
            patch.object(sys, "argv", argv),
            redirect_stdout(output),
        ):
            main()

        self.assertIn("Complete | 2026-01-12 (end of day, IST)\n"
                      "Verified historical weekly candles (IST)\n"
                      "  Week 2026-01-05 | Segment 1 | 2026-01-06 to 2026-01-09 | "
                      "O 100 H 112 L 98 C 109\n"
                      "Week-to-date low 115 | Prior weeks 1 | Valid zones 0", output.getvalue())
        self.assertIn("Invalid | Excluded opening week 2026-01-05 | Invalid daily OHLC for 2026-01-06",
                      output.getvalue())
        self.assertIn("Unverified | Excluded opening week 2026-01-05 | Session calendar unavailable",
                      output.getvalue())
