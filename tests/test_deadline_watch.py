"""Tests for tools/deadline_watch.py - the schedulable deadline check.

Run through the CLI, because the exit code is the contract a notifier relies
on. All companies are fictional.
"""
import csv
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "deadline_watch.py"

TODAY = "2026-09-03"
HEADER = (
    "date,company,sector,role,role_type,channel,status,contact_person,"
    "fit_rating,notes,cv_file,cover_letter_file,source,deadline"
).split(",")


class DeadlineWatchCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tracker = Path(self._tmp.name) / "tracker.csv"

    def write(self, *rows, header=HEADER, encoding="utf-8"):
        """Each row is (company, status, deadline)."""
        with self.tracker.open("w", encoding=encoding, newline="") as fh:
            writer = csv.DictWriter(fh, header, extrasaction="ignore")
            writer.writeheader()
            for company, status, deadline in rows:
                writer.writerow({"company": company, "role": "Intern", "status": status, "deadline": deadline})

    def run_tool(self, *args, expect=0, env=None):
        proc = subprocess.run(
            [sys.executable, str(TOOL), "--tracker", str(self.tracker), "--today", TODAY, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    def run_json(self, *args, expect=0):
        return json.loads(self.run_tool("--json", *args, expect=expect).stdout)

    @staticmethod
    def names(rows):
        return [row["company"] for row in rows]


class Classification(DeadlineWatchCase):
    def test_window_is_inclusive_and_soonest_first(self):
        self.write(
            ("Edge", "drafted", "2026-09-10"),
            ("Outside", "drafted", "2026-09-11"),
            ("Today", "drafted", "2026-09-03"),
            ("Yesterday", "drafted", "2026-09-02"),
            ("LongGone", "drafted", "2026-08-01"),
        )
        out = self.run_json(expect=3)
        self.assertEqual(self.names(out["closing"]), ["Today", "Edge"])
        self.assertEqual([r["days_left"] for r in out["closing"]], [0, 7])
        self.assertEqual(self.names(out["past"]), ["LongGone", "Yesterday"])
        self.assertTrue(out["urgent"])

    def test_days_changes_the_window(self):
        self.write(("Acme", "drafted", "2026-09-13"))
        self.run_tool()
        self.assertEqual(self.names(self.run_json("--days", "10", expect=3)["closing"]), ["Acme"])

    def test_only_drafted_rows_count(self):
        sent = ["applied", "interview", "offer", "hired", "rejected", "no_response",
                "no response", "offer_declined", "offer declined", "withdrawn"]
        self.write(*[(s, s, "2026-09-04") for s in sent], ("Acme", " Drafted ", "2026-09-04"))
        self.assertEqual(self.names(self.run_json(expect=3)["closing"]), ["Acme"])

    def test_missing_and_malformed_deadlines_are_reported_separately(self):
        self.write(
            ("Blank", "drafted", ""),
            ("Words", "drafted", "ASAP"),
            ("Euro", "drafted", "04.09.2026"),
            ("NoSuchDay", "drafted", "2026-02-30"),
        )
        out = self.run_json()
        self.assertEqual(self.names(out["no_deadline"]), ["Blank"])
        self.assertEqual(self.names(out["unparseable"]), ["Words", "Euro", "NoSuchDay"])
        text = self.run_tool().stdout
        self.assertIn("No deadline recorded (1)", text)
        self.assertIn("Euro - Intern: 04.09.2026", text)

    def test_legacy_rows_without_the_deadline_field(self):
        """Both legacy shapes: no column at all, and /outcome's header-only
        migration, which leaves old rows one field short."""
        self.write(("Old", "drafted", ""), header=HEADER[:-1])
        self.assertEqual(self.names(self.run_json()["no_deadline"]), ["Old"])
        text = self.tracker.read_text(encoding="utf-8")
        self.tracker.write_text(text.replace(",source", ",source,deadline", 1), encoding="utf-8")
        self.assertEqual(self.names(self.run_json()["no_deadline"]), ["Old"])


class ExitCodesAndInput(DeadlineWatchCase):
    def test_past_deadline_alone_is_listed_but_does_not_trip_the_notifier(self):
        self.write(("Acme", "drafted", "2026-09-01"))
        text = self.run_tool(expect=0).stdout
        self.assertIn("2026-09-01 (2 days ago)  Acme - Intern", text)

    def test_missing_tracker_is_an_error_not_an_all_clear(self):
        proc = self.run_tool(expect=1)
        self.assertIn("not found", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_unreadable_trackers_exit_1(self):
        for name, content in {
            "empty": b"",
            "semicolons": b"company;status;deadline\nAcme;drafted;2026-09-04\n",
            "not utf-8": b"company,status,deadline\n\xff\xfe,drafted,2026-09-04\n",
        }.items():
            with self.subTest(name):
                self.tracker.write_bytes(content)
                self.run_tool(expect=1)

    def test_bom_before_the_status_column_is_tolerated(self):
        self.write(("Acme", "drafted", "2026-09-04"), header=["status", "company", "deadline"], encoding="utf-8-sig")
        self.assertEqual(self.names(self.run_json(expect=3)["closing"]), ["Acme"])

    def test_usage_errors_do_not_collide_with_the_urgent_code(self):
        self.write()
        self.run_tool("--days", "-1", expect=2)
        self.run_tool("--days", "soon", expect=2)

    def test_narrow_stdout_encoding_does_not_crash(self):
        self.write(("Łódź Robotics", "drafted", "2026-09-04"))
        env = {**os.environ, "PYTHONIOENCODING": "ascii"}
        self.assertIn("Robotics", self.run_tool(expect=3, env=env).stdout)

    def test_tracker_is_never_modified(self):
        self.write(("Acme", "drafted", "2026-09-04"), ("Beta", "drafted", "2026-09-01"))
        before = self.tracker.read_bytes()
        self.run_tool(expect=3)
        self.run_tool("--json", expect=3)
        self.assertEqual(self.tracker.read_bytes(), before)
        self.assertEqual(list(self.tracker.parent.iterdir()), [self.tracker])


if __name__ == "__main__":
    unittest.main()
