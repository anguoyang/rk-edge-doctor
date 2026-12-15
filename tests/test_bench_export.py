import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from rkdoctor.bench_export import (BenchExportError, derive_soc_id,
                                   export_report_file, report_to_entry)
from rkdoctor.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "model_report_yolov8n.json"
RKBENCH_SRC = Path.home() / "workspace" / "rk-bench" / "repo" / "src"

META = {"model": "YOLOv8n", "task": "detect", "variant": "",
        "precision": "FP", "source_name": "RKNN Model Zoo",
        "source_url": "https://github.com/airockchip/rknn_model_zoo"}


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class ConversionTest(unittest.TestCase):
    def setUp(self):
        self.raw = FIXTURE.read_bytes()
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.entry = report_to_entry(load_fixture(), self.sha, dict(META))

    def test_latency_units_and_fps(self):
        self.assertEqual(self.entry["latency_ms"],
                         {"p50": 40.9, "p95": 42.5, "mean": 41.2,
                          "min": 39.8, "max": 44.1})
        self.assertEqual(self.entry["fps_p50"], 24.4)

    def test_board_environment(self):
        board = self.entry["board"]
        self.assertEqual(board["soc"], "rk3588")
        self.assertEqual(board["soc_model"], "Rockchip RK3588")
        self.assertEqual(board["board_label"], "rk3588")
        self.assertEqual(board["runtime"],
                         "2.3.2 (429f97ae6b@2025-04-09T09:09:27)")
        self.assertEqual(board["driver"], "0.9.8")
        self.assertEqual(board["os"], "Ubuntu 22.04.5 LTS")
        self.assertEqual(board["kernel"], "6.1.118")

    def test_identity_fields(self):
        entry = self.entry
        self.assertEqual(entry["model"], "YOLOv8n")
        self.assertEqual(entry["task"], "detect")
        self.assertEqual(entry["variant"], "")
        self.assertEqual(entry["precision"], "FP")
        self.assertEqual(entry["input_shape"], "1x640x640x3")
        self.assertEqual(entry["source"],
                         {"name": "RKNN Model Zoo",
                          "url": "https://github.com/airockchip/rknn_model_zoo"})
        self.assertEqual(entry["file"],
                         {"basename": "yolov8n.rknn", "sha256": "a" * 64,
                          "size_bytes": 6400000})
        self.assertEqual(entry["measured_at"], "2026-12-01T10:00:00+00:00")
        self.assertEqual(entry["verdict"], "MIXED")
        self.assertEqual(entry["tool_version"], "0.4.0")
        self.assertEqual(entry["thresholds"],
                         {"cpu_heavy_pct": 20.0, "npu_only_fallback_pct": 1.0,
                          "single_op_us": 100})

    def test_fallback_ops_are_stripped_to_entry_shape(self):
        self.assertEqual(self.entry["fallback_ops"],
                         [{"op_type": "Reshape", "time_us": 500,
                           "full_name": "Reshape:onnx::Reshape_1"}])
        self.assertEqual(self.entry["fallback_share_pct"], 1.235)

    def test_protocol_recorded_as_measured_not_rewritten(self):
        self.assertEqual(self.entry["protocol"],
                         {"warmup": 3, "runs": 20, "sessions": 1})
        self.assertTrue(any("not the rk-bench frozen protocol" in note
                            for note in self.entry["notes"]))

    def test_provenance(self):
        self.assertEqual(self.entry["status"], "measured")
        self.assertEqual(self.entry["provenance"],
                         {"origin": "first_party", "submitter": "",
                          "evidence_url": "", "report_sha256": self.sha})
        self.assertNotIn("failure", self.entry)

    def test_hostname_and_lib_path_never_leak(self):
        blob = json.dumps(self.entry, ensure_ascii=False)
        self.assertNotIn("hostname", blob)
        self.assertNotIn("rk2-fixture-hostname", blob)
        self.assertNotIn("lib_path", blob)
        self.assertNotIn("/usr/lib/librknnrt.so", blob)

    def test_export_report_file_hashes_exact_bytes(self):
        entry = export_report_file(FIXTURE, dict(META))
        self.assertEqual(entry["provenance"]["report_sha256"], self.sha)


class SocDerivationTest(unittest.TestCase):
    def test_known_strings(self):
        self.assertEqual(derive_soc_id("Rockchip RK3588"), "rk3588")
        self.assertEqual(derive_soc_id("Rockchip RK3588S"), "rk3588s")
        self.assertEqual(derive_soc_id("rockchip rk3576 evb"), "rk3576")

    def test_unknown_board_is_an_error_not_a_guess(self):
        self.assertIsNone(derive_soc_id("Some Vendor Board X123"))
        report = load_fixture()
        report["host"]["soc"] = "Some Vendor Board X123"
        with self.assertRaises(BenchExportError):
            report_to_entry(report, "0" * 64, dict(META))


class GuardrailTest(unittest.TestCase):
    def test_missing_meta_fields_are_all_listed(self):
        meta = dict(META)
        del meta["precision"]
        meta["source_url"] = None
        with self.assertRaises(BenchExportError) as caught:
            report_to_entry(load_fixture(), "0" * 64, meta)
        message = str(caught.exception)
        self.assertIn("precision", message)
        self.assertIn("source_url", message)
        # only the missing ones are named in the field list
        listed = message.split(":", 1)[1].split("—")[0]
        self.assertNotIn("variant", listed)
        self.assertNotIn("task", listed)

    def test_missing_environment_is_an_error(self):
        report = load_fixture()
        report["runtime"] = {"api_version": None, "drv_version": None,
                             "lib_path": None}
        with self.assertRaises(BenchExportError) as caught:
            report_to_entry(report, "0" * 64, dict(META))
        self.assertIn("runtime.api_version", str(caught.exception))

    def test_board_report_is_rejected(self):
        report = load_fixture()
        report["kind"] = "board"
        with self.assertRaises(BenchExportError):
            report_to_entry(report, "0" * 64, dict(META))

    def test_failed_report_exports_failed_status_with_stage(self):
        report = load_fixture()
        report["latency_us"] = {"p50": None, "p95": None, "mean": None,
                                "min": None, "max": None}
        report["perf"] = None
        report["verdict"] = "UNKNOWN"
        report["notes"] = ["runtime unavailable: librknnrt.so not found"]
        entry = report_to_entry(report, "0" * 64, dict(META))
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["failure"]["stage"], "runtime")
        self.assertIn("runtime unavailable", entry["failure"]["reason"])
        self.assertIsNone(entry["fps_p50"])
        self.assertIsNone(entry["fallback_share_pct"])


@unittest.skipUnless(RKBENCH_SRC.is_dir(),
                     "rk-bench checkout not present next to this repo")
class RkbenchLoadTest(unittest.TestCase):
    """Cross-check exported entries against rk-bench's own loader/gates."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(RKBENCH_SRC))
        from rkbench import leaderboard
        cls.leaderboard = leaderboard

    def setUp(self):
        raw = FIXTURE.read_bytes()
        self.entry = report_to_entry(
            load_fixture(), hashlib.sha256(raw).hexdigest(), dict(META))

    def _board_env(self):
        board = self.entry["board"]
        return {key: board[key]
                for key in ("soc", "board_label", "os", "kernel",
                            "soc_model", "driver", "runtime")}

    def test_entry_loads_as_schema_2_leaderboard(self):
        data = {"schema": 2, "generated_at": "2026-12-01T10:00:00+00:00",
                "board": self._board_env(), "entries": [self.entry]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "leaderboard.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = self.leaderboard.load_leaderboard(path)
        self.assertEqual(loaded["entries"][0], self.entry)

    def test_env_gate_accepts_match_and_rejects_mismatch(self):
        env = self._board_env()
        self.leaderboard.check_env_compatible(env, self.entry)
        other = dict(env, runtime="9.9.9")
        with self.assertRaises(self.leaderboard.LeaderboardError):
            self.leaderboard.check_env_compatible(other, self.entry)

    def test_protocol_gate_warns_on_session_mismatch(self):
        baseline = json.loads(json.dumps(self.entry))
        baseline["model"] = "OtherModel"
        baseline["protocol"] = {"warmup": 10, "runs": 50, "timer": "PERF_RUN",
                                "sessions": 3}
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.leaderboard.check_protocol_compatible([baseline], self.entry)
        self.assertIn("sessions", stderr.getvalue())


class CliExportTest(unittest.TestCase):
    def _run(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_prints_entry_json(self):
        code, out, _ = self._run(
            ["export-bench", str(FIXTURE), "--model", "YOLOv8n",
             "--task", "detect", "--variant", "", "--precision", "FP",
             "--source-name", "RKNN Model Zoo",
             "--source-url", "https://github.com/airockchip/rknn_model_zoo"])
        self.assertEqual(code, 0)
        entry = json.loads(out)
        self.assertEqual(entry["model"], "YOLOv8n")
        self.assertEqual(entry["latency_ms"]["p50"], 40.9)

    def test_cli_missing_precision_exits_2_and_names_it(self):
        code, _, err = self._run(
            ["export-bench", str(FIXTURE), "--task", "detect",
             "--variant", "", "--source-name", "RKNN Model Zoo",
             "--source-url", "https://example.invalid/zoo"])
        self.assertEqual(code, 2)
        self.assertIn("precision", err)

    def test_cli_missing_report_exits_2(self):
        code, _, _ = self._run(["export-bench", "/nonexistent/report.json"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
