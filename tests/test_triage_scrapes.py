from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import unittest

from triage_scrapes import diagnose, NAMESPACE, SERVICE, timestamp


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
AT = "2025-01-15T12:00:00Z"
NOW = datetime(2025, 1, 15, 12, tzinfo=timezone.utc)


def fixture(name):
    return json.loads((EXAMPLES / (name + ".json")).read_text(encoding="utf-8"))


class DiagnoseTests(unittest.TestCase):
    def setUp(self):
        self.service = fixture("service")

    def check(self, snapshot, limit=120):
        return diagnose(self.service, snapshot, now=NOW, max_age_seconds=limit)

    def test_healthy_ignores_same_service_name_in_other_namespace(self):
        result = self.check(fixture("healthy"))
        self.assertEqual(result["verdict"], "healthy")
        self.assertEqual(result["active"], [{"index": 1, "state": "up"}])

    def test_fresh_down_beats_up_and_unknown(self):
        snapshot = fixture("failed")
        active = snapshot["data"]["activeTargets"]
        active[1]["health"] = "unknown"
        result = self.check(snapshot)
        self.assertEqual(result["verdict"], "scrape-failed")
        self.assertEqual(result["active"], [{"index": 1, "state": "unknown-health"},
                                            {"index": 2, "state": "down"}])

    def test_dropped_only_and_no_match_are_distinct(self):
        snapshot = fixture("dropped")
        result = self.check(snapshot)
        self.assertEqual(result["verdict"], "dropped-only")
        self.assertEqual(result["droppedIndexes"], [0])
        self.assertEqual(result["active"], [])
        snapshot["data"]["droppedTargets"][0]["discoveredLabels"][SERVICE] = "another-service"
        self.assertEqual(self.check(snapshot)["verdict"], "no-matching-targets")

    def test_matching_dropped_entries_do_not_override_active_success(self):
        snapshot = fixture("healthy")
        snapshot["data"]["droppedTargets"] = fixture("dropped")["data"]["droppedTargets"]
        result = self.check(snapshot)
        self.assertEqual(result["verdict"], "healthy")
        self.assertEqual(result["droppedIndexes"], [0])

    def test_relabelled_identity_cannot_create_or_hide_a_match(self):
        snapshot = fixture("healthy")
        foreign, target = snapshot["data"]["activeTargets"]
        foreign["labels"].update({NAMESPACE: "demo", SERVICE: "demo-metrics"})
        target["labels"].update({NAMESPACE: "something-else", SERVICE: "another-service"})
        self.assertEqual(self.check(snapshot)["active"], [{"index": 1, "state": "up"}])

    def test_freshness_and_timestamp_edges(self):
        for value, expected in [
            ("2025-01-15T12:58:00+01:00", "up"),  # Exactly 120s, non-UTC offset.
            ("2025-01-15T11:57:59.999999Z", "stale"),
            (AT, "up"),
            ("2025-01-15T12:00:00.000001Z", "future-timestamp"),
            ("0001-01-01T00:00:00Z", "never-scraped"),
            (None, "never-scraped"),
            ("2025-01-15T12:00:00", "invalid-timestamp"),
            ("2025-01-15T12:00:00+00:60", "invalid-timestamp"),
            ("0001-01-01T00:00:00+01:00", "invalid-timestamp"),
        ]:
            with self.subTest(value=value):
                snapshot = fixture("healthy")
                snapshot["data"]["activeTargets"][1]["lastScrape"] = value
                result = self.check(snapshot)
                self.assertEqual(result["active"][0]["state"], expected)
                self.assertEqual(result["verdict"], "healthy" if expected == "up" else "unconfirmed-scrapes")

    def test_stale_down_does_not_prove_current_failure(self):
        result = self.check(fixture("failed"), limit=10)
        self.assertEqual(result["verdict"], "unconfirmed-scrapes")
        self.assertEqual([record["state"] for record in result["active"]], ["stale", "stale"])

    def test_one_fresh_up_does_not_hide_missing_health(self):
        snapshot = fixture("failed")
        del snapshot["data"]["activeTargets"][2]["health"]
        self.assertEqual(self.check(snapshot)["verdict"], "unconfirmed-scrapes")

    def test_missing_namespace_is_not_guessed(self):
        self.service["metadata"].pop("namespace")
        with self.assertRaisesRegex(ValueError, "explicit metadata.namespace"):
            self.check(fixture("healthy"))

    def test_rejects_api_error(self):
        with self.assertRaisesRegex(ValueError, "successful Prometheus"):
            self.check({"status": "error"})

    def test_rejects_incomplete_snapshot(self):
        snapshot = fixture("healthy")
        del snapshot["data"]["droppedTargets"]
        with self.assertRaisesRegex(ValueError, "droppedTargets must be an array"):
            self.check(snapshot)

    def test_rejects_missing_discovery_labels(self):
        snapshot = fixture("healthy")
        del snapshot["data"]["activeTargets"][0]["discoveredLabels"]
        with self.assertRaisesRegex(ValueError, "discoveredLabels must be an object"):
            self.check(snapshot)

    def test_timestamp_keeps_microseconds_from_prometheus_nanoseconds(self):
        self.assertEqual(timestamp("2025-01-15T11:59:45.123456789Z").microsecond, 123456)


class CliTests(unittest.TestCase):
    def invoke(self, fixture_name, *args):
        return subprocess.run([sys.executable, "triage_scrapes.py", "examples/service.json",
                               f"examples/{fixture_name}.json", "--at", AT, *args],
                              cwd=ROOT, capture_output=True, text=True, timeout=10)

    def test_exit_codes_and_reports(self):
        for name, args, code, verdict in [
            ("healthy", (), 0, "healthy"),
            ("failed", (), 1, "scrape-failed"),
            ("dropped", (), 1, "dropped-only"),
            ("healthy", ("--max-age-seconds", "10"), 3, "unconfirmed-scrapes"),
        ]:
            with self.subTest(name=name, args=args):
                result = self.invoke(name, *args)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(json.loads(result.stdout)["verdict"], verdict)
                self.assertEqual(result.stderr, "")
                self.assertNotIn("example.invalid", result.stdout)
                self.assertNotIn("503", result.stdout)

    def test_bad_age_exits_2_without_json(self):
        result = self.invoke("healthy", "--max-age-seconds", "0")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("positive integer", result.stderr)

    def test_unreadable_input_exits_2(self):
        result = self.invoke("not-a-fixture")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("input error", result.stderr)


if __name__ == "__main__":
    unittest.main()
