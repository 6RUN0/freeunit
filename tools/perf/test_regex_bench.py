"""Contract tests for the route-regex benchmark harness."""

import argparse
import importlib.util
import unittest
from pathlib import Path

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

    def test_invalid_status_depends_on_policy(self):
        self.assertEqual(regex_bench.expected_status("invalid1", None), 200)
        self.assertEqual(regex_bench.expected_status("invalid1", "bytes"), 200)
        self.assertEqual(regex_bench.expected_status("invalid1", "reject"), 400)
        self.assertEqual(regex_bench.expected_status("ascii1", "reject"), 200)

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
            regex_bench.check_responses(["invalid1"], None, "reject")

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
            policies={"A": None, "B": "reject"},
            cpus=(0, 1, 2),
            pcre2="10.49",
            compiler="gcc 16",
        )

        self.assertEqual(metadata["binary_a_sha256"], "aaa")
        self.assertEqual(metadata["binary_b_sha256"], "bbb")
        self.assertEqual(metadata["policy_a"], "default")
        self.assertEqual(metadata["policy_b"], "reject")
        self.assertEqual(metadata["load_cpus"], "0,1")
        self.assertEqual(metadata["server_cpu"], 2)
        self.assertEqual(metadata["pcre2_version"], "10.49")
        self.assertEqual(metadata["compiler_version"], "gcc 16")


if __name__ == "__main__":
    unittest.main()
