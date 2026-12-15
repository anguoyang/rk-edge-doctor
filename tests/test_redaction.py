"""Redaction layer and `board --share` bundle tests (unittest style)."""

from collections import namedtuple
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from rkdoctor.cli import main
from rkdoctor.probe import Probe
from rkdoctor.redaction import (HOSTNAME_PLACEHOLDER, collect_secrets,
                                find_leaks, redact_report, write_share_bundle)

FIXTURES = Path(__file__).parent / "fixtures"
REPO = Path(__file__).resolve().parents[1]
Usage = namedtuple("Usage", "total used free")
PASSWORD_URL = "rtsp://admin:s3cret@192.0.2.10:554/stream1"


def sample_report():
    return {
        "schema": 1, "tool_version": "0.4.0",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "host": {"hostname": "secret-board-01", "soc": "rk3588",
                 "os": "Debian", "kernel": "6.1.0"},
        "summary": {"pass": 1, "warn": 0, "fail": 0, "skip": 0},
        "verdict": "HEALTHY",
        "checks": [{"id": "soc", "title": "SoC", "status": "pass",
                    "value": {"soc": "rk3588"},
                    "detail": "seen on secret-board-01 via " + PASSWORD_URL,
                    "hint": None}],
    }


class RedactReportTests(unittest.TestCase):
    def test_hostname_replaced_everywhere(self):
        report = sample_report()
        cleaned = redact_report(report)
        self.assertEqual(cleaned["host"]["hostname"], HOSTNAME_PLACEHOLDER)
        self.assertNotIn("secret-board-01", json.dumps(cleaned))
        self.assertIn(HOSTNAME_PLACEHOLDER, cleaned["checks"][0]["detail"])

    def test_original_report_untouched(self):
        report = sample_report()
        redact_report(report)
        self.assertEqual(report["host"]["hostname"], "secret-board-01")
        self.assertIn(PASSWORD_URL, report["checks"][0]["detail"])

    def test_rtsp_password_masked(self):
        cleaned = redact_report(sample_report())
        blob = json.dumps(cleaned)
        self.assertNotIn("s3cret", blob)
        self.assertIn("admin:***@", cleaned["checks"][0]["detail"])

    def test_encoded_password_masked_in_both_forms(self):
        report = sample_report()
        report["checks"][0]["detail"] = "rtsp://admin:p%40ss@192.0.2.10/live"
        cleaned = redact_report(report)
        blob = json.dumps(cleaned)
        self.assertNotIn("p%40ss", blob)
        self.assertNotIn("p@ss", blob)

    def test_non_string_values_preserved(self):
        cleaned = redact_report(sample_report())
        self.assertEqual(cleaned["schema"], 1)
        self.assertEqual(cleaned["summary"], {"pass": 1, "warn": 0, "fail": 0, "skip": 0})
        self.assertIsNone(cleaned["checks"][0]["hint"])

    def test_collect_secrets(self):
        secrets = collect_secrets(sample_report())
        self.assertIn("secret-board-01", secrets)
        self.assertIn("s3cret", secrets)

    def test_find_leaks(self):
        self.assertEqual(find_leaks(["nothing here"], {"s3cret"}), [])
        self.assertEqual(find_leaks(["has s3cret inside"], {"s3cret"}), ["s3cret"])


class ShareBundleTests(unittest.TestCase):
    def test_bundle_written_redacted(self):
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            target = Path(directory) / "share.zip"
            write_share_bundle(sample_report(), str(target))
            with zipfile.ZipFile(target) as bundle:
                self.assertEqual(sorted(bundle.namelist()), ["report.html", "report.json"])
                json_text = bundle.read("report.json").decode("utf-8")
                html_text = bundle.read("report.html").decode("utf-8")
            for text in (json_text, html_text):
                self.assertNotIn("secret-board-01", text)
                self.assertNotIn("s3cret", text)
            self.assertIn(HOSTNAME_PLACEHOLDER, json_text)

    def test_self_check_blocks_leak_and_writes_nothing(self):
        with tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            target = Path(directory) / "share.zip"
            with patch("rkdoctor.redaction.redact_report", side_effect=lambda report: report):
                with self.assertRaises(ValueError) as error:
                    write_share_bundle(sample_report(), str(target))
            self.assertNotIn("s3cret", str(error.exception))
            self.assertFalse(target.exists())


class ShareCliTests(unittest.TestCase):
    def patched_probe(self):
        values = {"machine": "aarch64", "release": "6.1.0-fixture", "node": "test-host"}
        return (patch.object(Probe, "system", side_effect=values.get),
                patch.object(Probe, "disk_usage", return_value=Usage(1000, 500, 500)),
                patch.object(Probe, "python_module",
                             return_value={"present": False, "version": "unknown"}))

    def test_board_share_end_to_end(self):
        system, disk, module = self.patched_probe()
        with system, disk, module, tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            zip_path = Path(directory) / "share.zip"
            json_path = Path(directory) / "report.json"
            output = io.StringIO()
            with redirect_stdout(output):
                status = main(["board", "--quiet", "--root", str(FIXTURES / "fake_rk3588"),
                               "--json", str(json_path), "--share", str(zip_path)])
            self.assertEqual(status, 0)
            self.assertIn(str(zip_path), output.getvalue())
            with zipfile.ZipFile(zip_path) as bundle:
                shared = json.loads(bundle.read("report.json"))
            self.assertEqual(shared["host"]["hostname"], HOSTNAME_PLACEHOLDER)
            # The plain --json output keeps the original hostname: only the
            # share bundle is redacted.
            self.assertEqual(json.loads(json_path.read_text())["host"]["hostname"], "test-host")

    def test_board_without_share_has_no_bundle(self):
        system, disk, module = self.patched_probe()
        with system, disk, module, tempfile.TemporaryDirectory(dir=REPO / "tests") as directory:
            output = io.StringIO()
            with redirect_stdout(output):
                status = main(["board", "--quiet", "--root", str(FIXTURES / "fake_rk3588")])
            self.assertEqual(status, 0)
            self.assertEqual(output.getvalue().splitlines(),
                             ["HEALTHY | Reports: none requested"])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_share_failure_is_clean_error(self):
        system, disk, module = self.patched_probe()
        with system, disk, module, \
                patch("rkdoctor.cli.write_share_bundle", side_effect=ValueError("boom")), \
                redirect_stderr(io.StringIO()) as errors:
            status = main(["board", "--root", str(FIXTURES / "fake_x86"),
                           "--share", "whatever.zip"])
        self.assertEqual(status, 1)
        self.assertNotIn("Traceback", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
