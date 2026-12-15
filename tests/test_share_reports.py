"""`--share` bundles for model / rtsp / convert reports (unittest style)."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import platform
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch
import zipfile

from rkdoctor.cli import main
from rkdoctor.redaction import (HOSTNAME_PLACEHOLDER, redact_report,
                                write_share_bundle)
from rkdoctor.report import (render_convert_html, render_model_html,
                             render_rtsp_html)

from test_convert import make_onnx

REPO = Path(__file__).resolve().parents[1]
HOSTNAME = "secret-board-01"
LIB_PATH = "/home/operator/vendor/librknnrt.so"
PASSWORD = "s3cret"
RAW_URL = "rtsp://admin:%s@192.0.2.10:554/stream1" % PASSWORD


def model_report():
    return {
        "schema": 1, "kind": "model", "tool_version": "0.4.0",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "host": {"hostname": HOSTNAME, "soc": "Rockchip RK3588",
                 "os": "Debian GNU/Linux 12", "kernel": "6.1.0",
                 "loadavg": [0.1, 0.2, 0.3]},
        "runtime": {"api_version": "2.3.2", "drv_version": "0.9.8",
                    "lib_path": LIB_PATH},
        "model": {"file": "yolov8n.rknn", "size_bytes": 10, "sha256": "ab" * 32},
        "inputs": [], "outputs": [],
        "runs": {"warmup": 3, "measured": 20},
        "latency_us": {"p50": 100, "p95": 120, "mean": 105.0, "min": 90, "max": 130},
        "perf": {"fallback_share_pct": 0.0},
        "fallback_ops": [], "structural_cpu_ops": [], "op_type_ranking": [],
        "thresholds": {"cpu_heavy_pct": 20.0, "npu_only_fallback_pct": 1.0,
                       "single_op_us": 100},
        "drift": None, "verdict": "NPU_ONLY",
        "notes": ["cannot load " + LIB_PATH + ": file too short",
                  "measured on " + HOSTNAME],
    }


def rtsp_report():
    return {
        "schema": 1, "kind": "rtsp", "tool_version": "0.4.0",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "host": {"hostname": HOSTNAME, "soc": "Rockchip RK3588",
                 "kernel": "6.1.0", "loadavg": None},
        "stream": {"url": "rtsp://admin:***@192.0.2.10:554/stream1",
                   "transport": "udp", "duration_s": 15.0, "negotiated": None},
        "stats": {"fps_measured": 25.0, "loss_pct": 0.0, "jitter_ms": 1.0,
                  "bitrate_mbps": 4.0},
        "checks": [{"id": "reachability", "title": "RTSP reachable",
                    "status": "fail", "value": None,
                    "detail": "connect failed: " + RAW_URL + " refused",
                    "hint": "check the camera on " + HOSTNAME}],
        "verdict": "BROKEN",
        "notes": ["stream could not be opened from " + HOSTNAME],
    }


def convert_report():
    return {
        "schema": 1, "kind": "convert-check", "tool_version": "0.4.0",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "host": {"hostname": HOSTNAME, "kernel": "6.1.0", "loadavg": None},
        "target": "rk3588",
        "model": {"file": "net.onnx", "size_bytes": 10, "sha256": "cd" * 32},
        "onnx": {"opset": 17, "producer": "pytorch", "graph_name": "g",
                 "nodes": 3, "op_hist": {"Conv": 2, "Relu": 1},
                 "weights_mb": 0.5, "inputs": [], "outputs": []},
        "checks": [{"id": "parse", "title": "ONNX structure", "status": "pass",
                    "value": "3 nodes",
                    "detail": "exported on " + HOSTNAME, "hint": None}],
        "verdict": "READY", "notes": [],
    }


def read_bundle(zip_path):
    with zipfile.ZipFile(zip_path) as bundle:
        names = sorted(bundle.namelist())
        texts = {name: bundle.read(name).decode("utf-8") for name in names}
    return names, texts


class BundleTestsMixin:
    renderer = None
    builder = None
    secrets = ()

    def write_bundle(self, report, directory):
        target = Path(directory) / "share.zip"
        write_share_bundle(report, str(target), self.renderer)
        return target

    def test_bundle_written_redacted(self):
        report = self.builder()
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            names, texts = read_bundle(self.write_bundle(report, directory))
        self.assertEqual(names, ["report.html", "report.json"])
        for text in texts.values():
            for secret in self.secrets:
                self.assertNotIn(secret, text)
            self.assertIn(HOSTNAME_PLACEHOLDER, text)
        # The input report is left untouched.
        self.assertEqual(report["host"]["hostname"], HOSTNAME)

    def test_self_check_blocks_leak_and_writes_nothing(self):
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            target = Path(directory) / "share.zip"
            with patch("rkdoctor.redaction.redact_report",
                       side_effect=lambda report: report):
                with self.assertRaises(ValueError) as error:
                    write_share_bundle(self.builder(), str(target), self.renderer)
            for secret in self.secrets:
                self.assertNotIn(secret, str(error.exception))
            self.assertFalse(target.exists())


class ModelBundleTests(BundleTestsMixin, unittest.TestCase):
    renderer = staticmethod(render_model_html)
    builder = staticmethod(model_report)
    secrets = (HOSTNAME, LIB_PATH, "/home/operator")

    def test_lib_path_reduced_to_basename(self):
        cleaned = redact_report(model_report())
        self.assertEqual(cleaned["runtime"]["lib_path"], "librknnrt.so")
        self.assertIn("cannot load librknnrt.so: file too short", cleaned["notes"][0])
        self.assertEqual(model_report()["runtime"]["lib_path"], LIB_PATH)

    def test_model_file_name_kept(self):
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            _, texts = read_bundle(self.write_bundle(model_report(), directory))
        self.assertIn("yolov8n.rknn", texts["report.json"])


class RtspBundleTests(BundleTestsMixin, unittest.TestCase):
    renderer = staticmethod(render_rtsp_html)
    builder = staticmethod(rtsp_report)
    secrets = (HOSTNAME, PASSWORD)

    def test_raw_url_in_detail_masked(self):
        cleaned = redact_report(rtsp_report())
        detail = cleaned["checks"][0]["detail"]
        self.assertIn("admin:***@", detail)
        self.assertNotIn(PASSWORD, json.dumps(cleaned))

    def test_masked_stream_url_does_not_trip_self_check(self):
        # stream.url already carries the "***" mask; the bundle must
        # still be written (the mask is a placeholder, not a secret).
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            target = self.write_bundle(rtsp_report(), directory)
            _, texts = read_bundle(target)
        self.assertIn("admin:***@", texts["report.json"])


class ConvertBundleTests(BundleTestsMixin, unittest.TestCase):
    renderer = staticmethod(render_convert_html)
    builder = staticmethod(convert_report)
    secrets = (HOSTNAME,)

    def test_model_file_name_kept(self):
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            _, texts = read_bundle(self.write_bundle(convert_report(), directory))
        self.assertIn("net.onnx", texts["report.json"])


def without_timestamp(report):
    return {key: value for key, value in report.items() if key != "generated_at"}


def make_fake_lib(directory):
    """An existing but unloadable librknnrt.so stand-in.

    find_library() only honours the RKDOCTOR_RKNNRT override when the
    file exists, so the fake lib makes lib_path a real local path that
    the report then carries (and the bundle must reduce to a basename).
    """
    lib = Path(directory) / "vendor" / "librknnrt.so"
    lib.parent.mkdir(exist_ok=True)
    lib.write_bytes(b"not a real shared library")
    return lib


class ModelShareCliTests(unittest.TestCase):
    def run_model(self, directory, extra):
        model = Path(directory) / "m.rknn"
        model.write_bytes(b"junk")
        lib = Path(directory) / "vendor" / "librknnrt.so"
        with mock.patch.dict(os.environ, {"RKDOCTOR_RKNNRT": str(lib)}):
            with redirect_stdout(io.StringIO()):
                return main(["model", str(model)] + extra)

    def test_share_bundle_and_plain_json_unredacted(self):
        with tempfile.TemporaryDirectory() as directory:
            lib = make_fake_lib(directory)
            plain = Path(directory) / "plain.json"
            zip_path = Path(directory) / "share.zip"
            status = self.run_model(directory, ["--json", str(plain), "--share", str(zip_path)])
            self.assertEqual(status, 0)
            _, texts = read_bundle(zip_path)
            shared = json.loads(texts["report.json"])
            self.assertEqual(shared["host"]["hostname"], HOSTNAME_PLACEHOLDER)
            self.assertEqual(shared["runtime"]["lib_path"], "librknnrt.so")
            self.assertNotIn(str(lib.parent), texts["report.json"])
            self.assertNotIn(str(lib.parent), texts["report.html"])
            plain_report = json.loads(plain.read_text(encoding="utf-8"))
            self.assertEqual(plain_report["runtime"]["lib_path"], str(lib))
            node = platform.node()
            if node and node != "unknown":
                self.assertEqual(plain_report["host"]["hostname"], node)
                self.assertNotIn(node, texts["report.json"])

    def test_without_share_output_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            make_fake_lib(directory)
            with_share = Path(directory) / "a.json"
            without_share = Path(directory) / "b.json"
            zip_path = Path(directory) / "share.zip"
            self.assertEqual(self.run_model(
                directory, ["--json", str(with_share), "--share", str(zip_path)]), 0)
            self.assertEqual(self.run_model(directory, ["--json", str(without_share)]), 0)
            self.assertEqual(without_timestamp(json.loads(with_share.read_text())),
                             without_timestamp(json.loads(without_share.read_text())))


class RtspShareCliTests(unittest.TestCase):
    URL = "rtsp://admin:%s@127.0.0.1:55999/stream" % PASSWORD

    def run_rtsp(self, directory, extra):
        with redirect_stdout(io.StringIO()):
            return main(["rtsp", self.URL, "--duration", "0.1"] + extra)

    def test_share_bundle_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            plain = Path(directory) / "plain.json"
            zip_path = Path(directory) / "share.zip"
            status = self.run_rtsp(directory, ["--json", str(plain), "--share", str(zip_path)])
            self.assertEqual(status, 0)
            _, texts = read_bundle(zip_path)
            for text in texts.values():
                self.assertNotIn(PASSWORD, text)
                self.assertIn(HOSTNAME_PLACEHOLDER, text)
            plain_report = json.loads(plain.read_text(encoding="utf-8"))
            self.assertEqual(plain_report["stream"]["url"],
                             "rtsp://admin:***@127.0.0.1:55999/stream")
            node = platform.node()
            if node and node != "unknown":
                self.assertEqual(plain_report["host"]["hostname"], node)

    def test_without_share_output_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            with_share = Path(directory) / "a.json"
            without_share = Path(directory) / "b.json"
            zip_path = Path(directory) / "share.zip"
            self.assertEqual(self.run_rtsp(
                directory, ["--json", str(with_share), "--share", str(zip_path)]), 0)
            self.assertEqual(self.run_rtsp(directory, ["--json", str(without_share)]), 0)
            self.assertEqual(without_timestamp(json.loads(with_share.read_text())),
                             without_timestamp(json.loads(without_share.read_text())))


class ConvertShareCliTests(unittest.TestCase):
    def test_check_share_bundle_and_plain_json_unredacted(self):
        with tempfile.TemporaryDirectory() as directory:
            onnx = Path(directory) / "m.onnx"
            onnx.write_bytes(make_onnx(["Conv", "Relu"]))
            plain = Path(directory) / "plain.json"
            zip_path = Path(directory) / "share.zip"
            with redirect_stdout(io.StringIO()):
                status = main(["convert", "check", str(onnx),
                               "--json", str(plain), "--share", str(zip_path)])
            self.assertEqual(status, 0)
            _, texts = read_bundle(zip_path)
            shared = json.loads(texts["report.json"])
            self.assertEqual(shared["host"]["hostname"], HOSTNAME_PLACEHOLDER)
            plain_report = json.loads(plain.read_text(encoding="utf-8"))
            node = platform.node()
            if node and node != "unknown":
                self.assertEqual(plain_report["host"]["hostname"], node)
                self.assertNotIn(node, texts["report.json"])

    def test_check_without_share_output_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            onnx = Path(directory) / "m.onnx"
            onnx.write_bytes(make_onnx(["Conv", "Relu"]))
            with_share = Path(directory) / "a.json"
            without_share = Path(directory) / "b.json"
            zip_path = Path(directory) / "share.zip"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["convert", "check", str(onnx), "--json",
                                       str(with_share), "--share", str(zip_path)]), 0)
                self.assertEqual(main(["convert", "check", str(onnx),
                                       "--json", str(without_share)]), 0)
            self.assertEqual(without_timestamp(json.loads(with_share.read_text())),
                             without_timestamp(json.loads(without_share.read_text())))

    def test_verify_share_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            lib = make_fake_lib(directory)
            model = Path(directory) / "m.rknn"
            model.write_bytes(b"junk")
            zip_path = Path(directory) / "share.zip"
            with mock.patch.dict(os.environ, {"RKDOCTOR_RKNNRT": str(lib)}):
                with redirect_stdout(io.StringIO()):
                    status = main(["convert", "verify", str(model), "--share", str(zip_path)])
            self.assertEqual(status, 0)
            _, texts = read_bundle(zip_path)
            shared = json.loads(texts["report.json"])
            self.assertEqual(shared["convert_stage"], "verify")
            self.assertEqual(shared["host"]["hostname"], HOSTNAME_PLACEHOLDER)
            self.assertEqual(shared["runtime"]["lib_path"], "librknnrt.so")
            self.assertNotIn(str(lib.parent), texts["report.html"])


if __name__ == "__main__":
    unittest.main()
