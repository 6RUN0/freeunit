"""Contract tests for the route-regex benchmark harness."""

import argparse
import csv
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

SPEC = importlib.util.spec_from_file_location(
    "regex_bench", Path(__file__).with_name("regex-bench.py")
)
regex_bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(regex_bench)


class RegexBenchTest(unittest.TestCase):
    """Pin configuration, status, ordering and recorded metadata."""

    def test_build_config_omits_default_policy(self):
        config = regex_bench.build_config("/tmp/http", 1, None)

        self.assertEqual(config["settings"], {"listen_threads": 1})

    def test_build_config_sets_independent_policy(self):
        config = regex_bench.build_config("/tmp/http", 1, "reject")

        self.assertEqual(
            config["settings"]["http"]["route_regex_invalid_utf8"],
            "reject",
        )

    def test_invalid_status_depends_on_effective_policy(self):
        self.assertEqual(regex_bench.expected_status("invalid1", "bytes"), 200)
        self.assertEqual(regex_bench.expected_status("invalid1", "reject"), 400)
        self.assertEqual(regex_bench.expected_status("ascii1", "reject"), 200)

    def test_each_arm_requires_exactly_one_policy_source(self):
        args = SimpleNamespace(
            policy_a=None,
            default_policy_a="bytes",
            policy_b="reject",
            default_policy_b=None,
        )
        configured, effective = regex_bench.resolve_policies(args)
        self.assertEqual(configured, {"A": None, "B": "reject"})
        self.assertEqual(effective, {"A": "bytes", "B": "reject"})

        args.policy_a = "bytes"
        with self.assertRaisesRegex(ValueError, "arm A.*exactly one"):
            regex_bench.resolve_policies(args)
        args.default_policy_a = None
        args.policy_a = None
        with self.assertRaisesRegex(ValueError, "arm A.*exactly one"):
            regex_bench.resolve_policies(args)

    def test_rejection_accepts_body_and_connection_policy(self):
        self.assertEqual(regex_bench.response_options(200), ["-status", "200"])
        self.assertEqual(
            regex_bench.response_options(400),
            ["-status", "400", "-body-bytes", "-1", "-connection", "any"],
        )

    def test_comparison_requires_identical_statuses(self):
        regex_bench.check_responses(["utf1"], "bytes", "reject")
        regex_bench.check_responses(["invalid1"], "reject", "reject")
        with self.assertRaisesRegex(ValueError, "invalid1"):
            regex_bench.check_responses(["invalid1"], "bytes", "reject")

    def test_parse_cases_rejects_unknown_workload(self):
        self.assertEqual(
            regex_bench.parse_cases("return,invalid1"), ["return", "invalid1"]
        )
        with self.assertRaisesRegex(argparse.ArgumentTypeError, "unknown cases"):
            regex_bench.parse_cases("return,missing")

    def test_directions_swap_processes_without_swapping_logical_arms(self):
        self.assertEqual(
            regex_bench.directions(True),
            (("AB", {"A": "A", "B": "B"}), ("BA", {"A": "B", "B": "A"})),
        )

    def test_row_metadata_identifies_binaries_and_environment(self):
        metadata = regex_bench.row_metadata(
            hashes={"A": "aaa", "B": "bbb"},
            configured={"A": None, "B": "reject"},
            effective={"A": "bytes", "B": "reject"},
            cpus=(0, 1, 2),
            pcre2="10.49",
            compiler="gcc 16",
        )

        self.assertEqual(metadata["binary_a_sha256"], "aaa")
        self.assertEqual(metadata["binary_b_sha256"], "bbb")
        self.assertEqual(metadata["configured_policy_a"], "absent")
        self.assertEqual(metadata["configured_policy_b"], "reject")
        self.assertEqual(metadata["effective_policy_a"], "bytes")
        self.assertEqual(metadata["effective_policy_b"], "reject")
        self.assertEqual(metadata["load_cpus"], "0,1")
        self.assertEqual(metadata["server_cpu"], 2)
        self.assertEqual(metadata["measurement_pcre2_version"], "10.49")
        self.assertEqual(metadata["measurement_compiler_version"], "gcc 16")

    def test_new_series_requires_every_expected_row_in_order(self):
        manifest = regex_bench.build_series_manifest(
            cases=["return", "ascii1"],
            reverse=True,
            blocks=2,
            rate=8000,
            count=4000,
            rate_count=3200,
        )
        rows = [
            dict(zip(regex_bench.SERIES_FIELDS, values))
            for values in regex_bench.expected_series_rows(manifest)
        ]
        regex_bench.validate_series(rows, manifest)

        for invalid in (
            {"rates": [0]},
            {"rates": [0, 0]},
            {"cases": []},
            {"cases": ["return", "return"]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                regex_bench.validate_manifest({**manifest, **invalid})

        for mutation in ("missing", "duplicate", "reordered"):
            changed = list(rows)
            if mutation == "missing":
                changed.pop()
            elif mutation == "duplicate":
                changed[-1] = changed[-2]
            else:
                changed[-1], changed[-2] = changed[-2], changed[-1]
            with (
                self.subTest(mutation=mutation),
                self.assertRaisesRegex(ValueError, "incomplete series"),
            ):
                regex_bench.validate_series(changed, manifest)

        removals = {
            "direction": lambda row: row["direction"] != "BA",
            "case": lambda row: row["case"] != "ascii1",
            "rate": lambda row: row["rate"] != "8000",
            "block": lambda row: row["block"] != "2",
        }
        for dimension, keep in removals.items():
            with (
                self.subTest(dimension=dimension),
                self.assertRaisesRegex(ValueError, "incomplete series"),
            ):
                regex_bench.validate_series(
                    [row for row in rows if keep(row)], manifest
                )

    def test_historical_csv_is_readable_but_not_release_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "old.csv"
            rows = self._summary_rows()
            with output.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)

            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                regex_bench.summarize(output)
            self.assertIn("UNVERIFIED historical CSV", stderr.getvalue())
            with self.assertRaisesRegex(ValueError, "series manifest"):
                regex_bench.summarize(output, require_complete=True)

    def test_manifest_is_written_before_run_and_checks_partial_csv(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "new.csv"
            manifest = regex_bench.build_series_manifest(
                cases=["return"],
                reverse=False,
                blocks=2,
                rate=8000,
                count=4000,
                rate_count=3200,
            )
            regex_bench.write_series_manifest(output, manifest)
            self.assertEqual(
                json.loads(regex_bench.series_path(output).read_text()), manifest
            )
            output.write_text("direction,case,rate,count,block,slot,arm\n")
            with self.assertRaisesRegex(ValueError, "incomplete series"):
                regex_bench.summarize(output)

            manifest["order"] = "AB"
            with self.assertRaisesRegex(ValueError, "manifest order"):
                regex_bench.validate_series([], manifest)

    def test_new_csv_without_manifest_is_not_treated_as_historical(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "new.csv"
            output.write_text(
                "configured_policy_a,effective_policy_a,direction,case,rate\n"
            )
            with self.assertRaisesRegex(ValueError, "new-format CSV.*manifest"):
                regex_bench.summarize(output)

    @staticmethod
    def _summary_rows():
        rows = []
        for block in (1, 2):
            for slot, arm in enumerate(regex_bench.ORDER):
                rows.append(
                    {
                        "direction": "AB",
                        "case": "return",
                        "rate": "0",
                        "count": "4000",
                        "block": str(block),
                        "slot": str(slot),
                        "arm": arm,
                        "rps": "100",
                        "p50_us": "1",
                        "p95_us": "2",
                        "p99_us": "3",
                        "cpu_us": "4",
                        "rss_kib": "5",
                    }
                )
        return rows


if __name__ == "__main__":
    unittest.main()
