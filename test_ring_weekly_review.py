"""Tests for the weekly review using synthetic data and a fake CLI."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from ring_weekly_review import (
    ReviewError,
    latest_completed_saturday,
    parse_ndjson,
    write_new_note,
)


SCRIPT = Path(__file__).with_name("ring_weekly_review.py")
FIELDS = {
    "sleep-periods": {"day", "type", "average_hrv", "total_sleep_duration", "bedtime_end"},
    "readiness": {"day", "score"},
    "stress": {"day", "stress_high", "recovery_high"},
}
REPORT_NAME = "2025-01-11.md"
FAKE_OURA = """\
import json
import os
from pathlib import Path
import sys

endpoint, *_ = sys.argv[1:]
with Path(os.environ["TEST_OURA_CALLS"]).open("a", encoding="utf-8") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
fixtures = json.loads(Path(os.environ["TEST_OURA_FIXTURE"]).read_text(encoding="utf-8"))
fixture = fixtures[endpoint]
for row in fixture["records"]:
    print(json.dumps(row))
if fixture["summary"] is not None:
    print(json.dumps(fixture["summary"]))
print(fixture["stderr"], file=sys.stderr)
raise SystemExit(fixture["exit"])
"""


def ndjson(*records):
    return b"".join(json.dumps(row).encode("utf-8") + b"\n" for row in records)


def summary(endpoint, count, **changes):
    return {"type": "summary", "endpoint": endpoint, "count": count, "ok": True} | changes


def sleep_record(day, hrv, duration=28_800, bedtime_end=None, sleep_type="long_sleep"):
    return {
        "day": day,
        "type": sleep_type,
        "average_hrv": hrv,
        "total_sleep_duration": duration,
        "bedtime_end": bedtime_end or f"{day}T07:00:00+08:00",
    }


class DateTests(unittest.TestCase):
    def test_saturday_only_counts_after_hong_kong_midnight(self):
        before = datetime(2025, 1, 11, 15, 59, 59, tzinfo=timezone.utc)
        after = datetime(2025, 1, 11, 16, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(latest_completed_saturday(before), date(2025, 1, 4))
        self.assertEqual(latest_completed_saturday(after), date(2025, 1, 11))

    def test_midweek_uses_previous_saturday(self):
        wednesday = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(latest_completed_saturday(wednesday), date(2025, 1, 11))


class PaginationTests(unittest.TestCase):
    def test_data_and_empty_success(self):
        row = {"day": "2025-01-11", "stress_high": 0}
        self.assertEqual(parse_ndjson(ndjson(row, summary("stress", 1)), "stress"), [row])
        self.assertEqual(parse_ndjson(ndjson(summary("stress", 0)), "stress"), [])

    def test_rejects_incomplete_or_invalid_streams(self):
        row = {"day": "2025-01-11", "stress_high": 0}
        terminal = summary("stress", 1)
        cases = {
            "missing summary": ndjson(row),
            "early summary": ndjson(terminal, row),
            "duplicate summary": ndjson(row, terminal, terminal),
            "wrong endpoint": ndjson(row, summary("readiness", 1)),
            "wrong count": ndjson(row, summary("stress", 2)),
            "boolean count": ndjson(row, summary("stress", True)),
            "pagination error": ndjson(row, summary("stress", 1, ok=False, error={})),
            "non-boolean ok": ndjson(row, summary("stress", 1, ok=1)),
            "invalid json": b'{"day":\n' + ndjson(terminal),
            "invalid utf8": b"\xff\n" + ndjson(terminal),
            "non-object row": ndjson([], terminal),
        }
        for name, stream in cases.items():
            with self.subTest(name=name), self.assertRaises(ReviewError):
                parse_ndjson(stream, "stress")


class AtomicWriteTests(unittest.TestCase):
    def test_concurrent_writes_publish_exactly_one_complete_note(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            destination = directory / REPORT_NAME
            writers_ready = Barrier(2)
            reports = ["first synthetic note\n" * 100, "second synthetic note\n" * 100]

            def write(report):
                writers_ready.wait(timeout=5)
                return write_new_note(destination, report)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(write, reports))

            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 1)
            self.assertEqual(destination.read_text(encoding="utf-8"), reports[results.index(True)])
            self.assertEqual(list(directory.iterdir()), [destination])


class CommandTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.directory = Path(temp)
        self.output = self.directory / "local notes"
        self.calls = self.directory / "calls.ndjson"
        self.fixture = self.directory / "fixture.json"
        bin_dir = self.directory / "fake cli"
        bin_dir.mkdir()
        fake_script = bin_dir / "fake_oura.py"
        fake_script.write_text(FAKE_OURA, encoding="utf-8")
        executable = bin_dir / "oura"
        python = shlex.quote(sys.executable)
        fake_command = shlex.quote(str(fake_script))
        executable.write_text(f'#!/bin/sh\nexec {python} {fake_command} "$@"\n', encoding="utf-8")
        executable.chmod(0o700)
        self.environment = {
            "PATH": str(bin_dir),
            "TEST_OURA_CALLS": str(self.calls),
            "TEST_OURA_FIXTURE": str(self.fixture),
        }
        self.fixtures = {
            endpoint: {"records": [], "summary": summary(endpoint, 0), "stderr": "", "exit": 0}
            for endpoint in FIELDS
        }

    def set_records(self, endpoint, *rows):
        self.fixtures[endpoint]["records"] = rows
        self.fixtures[endpoint]["summary"] = summary(endpoint, len(rows))

    def run_review(self, week_ending="2025-01-11", output=None):
        self.fixture.write_text(json.dumps(self.fixtures), encoding="utf-8")
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--output-dir",
                str(output if output is not None else self.output),
                "--week-ending",
                week_ending,
            ],
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def invoked_commands(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text(encoding="utf-8").splitlines()]

    def test_builds_both_windows_and_retains_zero_values(self):
        self.set_records(
            "sleep-periods",
            sleep_record("2024-12-28", 199),
            sleep_record("2025-01-12", 199),
            sleep_record("2024-12-29", 50),
            sleep_record("2025-01-04", 70),
            sleep_record("2025-01-05", 60),
            sleep_record("2025-01-05", 10, duration=18_000),
            sleep_record("2025-01-10", None),
            sleep_record("2025-01-10", 199, sleep_type="late_nap"),
            sleep_record("2025-01-11", 80),
        )
        self.set_records(
            "readiness",
            {"day": "2024-12-29", "score": 60},
            {"day": "2025-01-05", "score": 0},
            {"day": "2025-01-11", "score": 90},
        )
        self.set_records(
            "stress",
            {"day": "2024-12-29", "stress_high": 3_600, "recovery_high": None},
            {"day": "2025-01-05", "stress_high": 0, "recovery_high": 0},
            {"day": "2025-01-06", "stress_high": 1_800, "recovery_high": 1_800},
            {"day": "2025-01-07", "stress_high": None, "recovery_high": 2_700},
        )

        result = self.run_review()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = (self.output / REPORT_NAME).read_text(encoding="utf-8")
        for boundary in ("2024-12-29", "2025-01-04", "2025-01-05", "2025-01-11"):
            self.assertIn(boundary, report)
        metrics = {
            "夜间 HRV": ("ms", "70.0", "2/7", "60.0", "2/7", "+10.0"),
            "恢复准备度 (Readiness)": ("分", "45.0", "2/7", "60.0", "1/7", "-15.0"),
            "日间高压力 (Daytime Stress)": ("min/日", "15.0", "2/7", "60.0", "1/7", "-45.0"),
            "日间恢复 (Daytime Recovery)": ("min/日", "25.0", "3/7", "—", "0/7", "—"),
        }
        for label, values in metrics.items():
            with self.subTest(label=label):
                row = next(line for line in report.splitlines() if line.startswith(f"| {label} |"))
                cells = tuple(cell.strip() for cell in row.split("|")[2:-1])
                self.assertEqual(cells, values)

        calls = self.invoked_commands()
        self.assertEqual([args[0] for args in calls], list(FIELDS))
        for endpoint, *args in calls:
            self.assertIn("--all", args)
            self.assertEqual(args[args.index("--start") + 1], "2024-12-28")
            self.assertEqual(args[args.index("--end") + 1], "2025-01-12")
            self.assertEqual(set(args[args.index("--fields") + 1].split(",")), FIELDS[endpoint])

    def test_ties_choose_latest_bedtime_then_greater_hrv_in_either_order(self):
        rows = (
            sleep_record("2025-01-11", 66, bedtime_end="2025-01-11T06:00:00+08:00"),
            sleep_record("2025-01-11", 42, bedtime_end="2025-01-11T07:00:00+08:00"),
            sleep_record("2025-01-11", 51, bedtime_end="2025-01-11T07:00:00+08:00"),
        )
        self.set_records("sleep-periods", *rows)
        complete = self.run_review()
        self.assertEqual(complete.returncode, 0, complete.stderr)
        first_report = (self.output / REPORT_NAME).read_bytes()
        self.assertIn(b"51.0", first_report)

        second_output = self.directory / "second run"
        self.set_records("sleep-periods", *reversed(rows))
        complete = self.run_review(output=second_output)
        self.assertEqual(complete.returncode, 0, complete.stderr)
        self.assertEqual((second_output / REPORT_NAME).read_bytes(), first_report)

    def test_all_empty_windows_show_missing(self):
        result = self.run_review()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = (self.output / REPORT_NAME).read_text(encoding="utf-8")
        self.assertGreaterEqual(report.count("0/7"), 8)
        self.assertIn("—", report)

    def test_partial_pagination_does_not_publish_or_expose_raw_diagnostics(self):
        self.set_records("stress", {"day": "2025-01-11", "stress_high": 120})
        self.fixtures["stress"].update(
            {
                "summary": summary(
                    "stress", 1, ok=False, error={"message": "synthetic-private-stdout"}
                ),
                "stderr": "synthetic-private-stderr",
                "exit": 6,
            }
        )
        result = self.run_review()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse((self.output / REPORT_NAME).exists())
        self.assertEqual([args[0] for args in self.invoked_commands()], list(FIELDS))
        self.assertIn("stress", result.stderr)
        self.assertNotIn("synthetic-private", result.stdout + result.stderr)

    def test_missing_summary_stops_following_calls_even_with_zero_exit(self):
        self.set_records("readiness", {"day": "2025-01-11", "score": 80})
        self.fixtures["readiness"]["summary"] = None
        result = self.run_review()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse((self.output / REPORT_NAME).exists())
        self.assertEqual([args[0] for args in self.invoked_commands()], ["sleep-periods", "readiness"])

    def test_existing_note_keeps_human_edits(self):
        self.output.mkdir()
        destination = self.output / REPORT_NAME
        original = "# 手工复盘\n\n合成记录，只供测试。\n"
        destination.write_text(original, encoding="utf-8")
        result = self.run_review()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(destination.read_text(encoding="utf-8"), original)

    def test_invalid_week_ending_stops_before_querying(self):
        for day in ("2025-01-10", "9999-12-25"):
            with self.subTest(day=day):
                result = self.run_review(week_ending=day)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.invoked_commands(), [])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
