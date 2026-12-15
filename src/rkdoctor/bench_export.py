"""Export a model report as an rk-bench leaderboard entry (schema 2).

rk-bench (github.com/anguoyang/rk-bench) is the public measured-data
database; its entries are the shared schema both projects publish in.
This adapter converts one rkdoctor schema-1 model report into one
schema-2 entry. It only converts — whether an exported entry is merged
into rk-bench's data/leaderboard.json is a separate decision, taken
outside this tool.

Field mapping notes (the two reports use similar names for different
things; see the alignment plan):

- latency: the doctor measures microseconds (latency_us), rk-bench
  publishes milliseconds (latency_ms) — values are divided by 1000.
- host.soc in a model report is the raw device-tree model string
  ("Rockchip RK3588 ..."); an entry's board.soc is the short SoC id
  ("rk3588") and board.soc_model is the public model string, derived
  with the same rules rk-bench uses (normalize_soc_model there).
- board.runtime is the RKNN api_version string and board.driver the
  drv_version, exactly as rk-bench's own runner records them.
- host.hostname (and runtime.lib_path) never enter an entry: rk-bench
  does not collect host-identifying fields.
- protocol is recorded as measured: the doctor runs a single session
  (default warmup 3 + 20 runs), which is NOT the rk-bench frozen
  protocol (3 sessions, warmup 10 + 50 runs, PERF_RUN). The entry
  carries the real protocol plus a note saying so; rk-bench warns on
  the mismatch when such an entry is added.
- task/variant/precision/source do not exist in a doctor report and are
  never guessed: the caller must supply them explicitly.
"""

import hashlib
import json
from pathlib import Path


class BenchExportError(Exception):
    pass


# Mirrors rk-bench's bench._KNOWN_SOC_MODELS: only a Rockchip-branded
# device-tree string or this mapping is ever published as soc_model, so
# vendor/OEM board names are not leaked into the public database.
_KNOWN_SOC_MODELS = {"rk3588": "Rockchip RK3588", "rk3588s": "Rockchip RK3588S",
                     "rk3576": "Rockchip RK3576", "rk3568": "Rockchip RK3568",
                     "rk3566": "Rockchip RK3566", "rk3562": "Rockchip RK3562"}
# Longest first so "rk3588s" wins over "rk3588" when both could match.
_SOC_TOKENS = sorted(_KNOWN_SOC_MODELS, key=len, reverse=True)

_REQUIRED_META = ("task", "variant", "precision", "source_name", "source_url")

_FAILURE_STAGES = (("runtime unavailable", "runtime"),
                   ("model load failed", "load"),
                   ("dynamic input shape", "dynamic-shape"),
                   ("PERF_DETAIL returned no layer rows", "perf-unavailable"),
                   ("diagnosis failed", "runtime"))


def derive_soc_id(raw_model) -> str:
    """Short SoC id ("rk3588") from a device-tree model string.

    Returns None when the string names no SoC this adapter knows;
    exporting with a guessed id would corrupt rk-bench's environment
    gate, so callers must treat None as an error.
    """
    text = str(raw_model or "").lower()
    for token in _SOC_TOKENS:
        if token in text:
            return token
    return None


def normalize_soc_model(soc: str, raw) -> str:
    """Public-safe SoC model string; same rule as rk-bench's."""
    if raw and "rockchip" in str(raw).lower():
        return str(raw)
    return _KNOWN_SOC_MODELS.get((soc or "").lower(), "unknown")


def _failure_from_notes(notes) -> dict:
    stage = "unknown"
    for note in notes:
        for prefix, name in _FAILURE_STAGES:
            if str(note).startswith(prefix):
                stage = name
                break
        if stage != "unknown":
            break
    reason = "; ".join(str(note) for note in notes) or "not measured"
    return {"reason": reason, "stage": stage}


def report_to_entry(report: dict, report_sha256: str, meta: dict) -> dict:
    """Convert one schema-1 model report dict into a schema-2 entry.

    meta must carry task, variant, precision, source_name, source_url
    (variant may be ""); model (display name), board_label and
    submitter are optional. Raises BenchExportError listing everything
    that is missing or unusable instead of inventing values.
    """
    if report.get("kind") != "model":
        raise BenchExportError(
            "not a model report (kind=%r); only model reports export "
            "to leaderboard entries" % (report.get("kind"),))
    missing = [key for key in _REQUIRED_META if meta.get(key) is None]
    if missing:
        raise BenchExportError(
            "missing required export fields: %s — a model report does "
            "not record them; supply them explicitly" % ", ".join(missing))

    host = report.get("host") or {}
    runtime = report.get("runtime") or {}
    env_missing = []
    if not host.get("soc"):
        env_missing.append("host.soc")
    if not runtime.get("api_version"):
        env_missing.append("runtime.api_version")
    if not runtime.get("drv_version"):
        env_missing.append("runtime.drv_version")
    if env_missing:
        raise BenchExportError(
            "report carries no usable board environment (%s); was the "
            "RKNN runtime available when it was measured?"
            % ", ".join(env_missing))
    soc = derive_soc_id(host["soc"])
    if soc is None:
        raise BenchExportError(
            "cannot derive an SoC id from the report's device-tree "
            "model %r" % (host["soc"],))

    model = report.get("model") or {}
    latency_us = report.get("latency_us") or {}
    latency_ms = {key: (round(value / 1000.0, 3) if value is not None else None)
                  for key, value in latency_us.items()}
    p50_us = latency_us.get("p50")
    runs = report.get("runs") or {}
    protocol = {"warmup": runs.get("warmup", 0),
                "runs": runs.get("measured", 0),
                "sessions": 1}
    notes = [str(note) for note in report.get("notes") or []]
    notes.append(
        "exported from an rk-edge-doctor model report: single session, "
        "doctor protocol (warmup %s + %s runs), not the rk-bench frozen "
        "protocol" % (protocol["warmup"], protocol["runs"]))
    perf = report.get("perf") or {}
    inputs = report.get("inputs") or []
    entry = {
        "model": meta.get("model") or Path(str(model.get("file") or "model")).stem,
        "task": meta["task"],
        "variant": meta["variant"],
        "precision": meta["precision"],
        "input_shape": ("x".join(str(dim) for dim in inputs[0]["dims"])
                        if inputs and inputs[0].get("dims") else ""),
        "source": {"name": meta["source_name"], "url": meta["source_url"]},
        "file": {"basename": model.get("file"),
                 "sha256": model.get("sha256"),
                 "size_bytes": model.get("size_bytes")},
        "board": {"soc": soc,
                  "board_label": meta.get("board_label") or soc,
                  "os": host.get("os") or "unknown",
                  "kernel": host.get("kernel") or "unknown",
                  "soc_model": normalize_soc_model(soc, host["soc"]),
                  "driver": runtime["drv_version"],
                  "runtime": runtime["api_version"],
                  "loadavg": host.get("loadavg")},
        "measured_at": report.get("generated_at"),
        "protocol": protocol,
        "latency_ms": latency_ms,
        "fps_p50": (round(1000000.0 / p50_us, 1) if p50_us else None),
        "verdict": report.get("verdict"),
        "fallback_ops": [{"op_type": op.get("op_type"),
                          "time_us": op.get("time_us"),
                          "full_name": op.get("full_name")}
                         for op in report.get("fallback_ops") or []],
        "fallback_share_pct": perf.get("fallback_share_pct"),
        "memory": {},
        "notes": notes,
        "status": "measured" if p50_us is not None else "failed",
        "provenance": {"origin": "first_party",
                       "submitter": meta.get("submitter") or "",
                       "evidence_url": "",
                       "report_sha256": report_sha256},
        "thresholds": dict(report.get("thresholds") or
                           {"cpu_heavy_pct": 20.0, "npu_only_fallback_pct": 1.0,
                            "single_op_us": 100}),
    }
    if report.get("tool_version"):
        entry["tool_version"] = report["tool_version"]
    if entry["status"] == "failed":
        entry["failure"] = _failure_from_notes(report.get("notes") or [])
    return entry


def export_report_file(path: Path, meta: dict) -> dict:
    """Read a model report JSON file and convert it to an entry.

    The entry's provenance.report_sha256 is the hash of the report
    file's exact bytes, so the published row can be traced back to the
    report it came from.
    """
    raw = path.read_bytes()
    try:
        report = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise BenchExportError("cannot parse report %s: %s" % (path, error))
    return report_to_entry(report, hashlib.sha256(raw).hexdigest(), meta)
