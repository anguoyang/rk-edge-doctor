"""Field-level redaction for shareable reports.

A report that leaves the board (support tickets, vendor mail, public
issues) must not carry the board's hostname, any RTSP password that
happened to land in a free-text field, or local filesystem paths
(``*_path`` fields such as the runtime library path are reduced to
their basename, and the full path is scrubbed from free text too).
``redact_report`` returns a cleaned deep copy; ``write_share_bundle``
renders that copy as JSON + HTML, verifies no collected secret
survived, and only then writes a single zip.  Nothing here mutates
the original report.
"""

import json
from pathlib import Path
import re
import zipfile

from .report import render_html
from .rtsp_client import parse_rtsp_url, redact_url

HOSTNAME_PLACEHOLDER = "redacted-host"
_RTSP_URL = re.compile(r"rtsp://[^\s\"'<>\)\]]+")
_MASKED_PASSWORD = "***"


def _is_path_key(key) -> bool:
    return key == "path" or (isinstance(key, str) and key.endswith("_path"))


def _basename(path: str) -> str:
    return Path(path.rstrip("/")).name or path


def _collect_paths(value, key=None) -> set:
    """Absolute local paths held in ``*_path`` fields (e.g. lib_path)."""
    paths = set()
    if isinstance(value, dict):
        for item_key, item in value.items():
            paths.update(_collect_paths(item, item_key))
    elif isinstance(value, list):
        for item in value:
            paths.update(_collect_paths(item, key))
    elif isinstance(value, str) and key is not None and _is_path_key(key) and "/" in value:
        paths.add(value)
    return paths


def _iter_strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)
    elif isinstance(value, str):
        yield value


def _raw_password(url: str):
    """Password exactly as written in the URL text (still %-encoded)."""
    _, _, rest = url.partition("://")
    userinfo, _, _ = rest.rpartition("@")
    if ":" in userinfo:
        return userinfo.split(":", 1)[1] or None
    return None


def collect_secrets(report: dict) -> set:
    """Values that must not survive redaction.

    The hostname, RTSP passwords (an already-masked ``***`` password is
    the placeholder, not a secret), and absolute paths from ``*_path``
    fields.
    """
    secrets = set()
    host = report.get("host") if isinstance(report, dict) else None
    hostname = host.get("hostname") if isinstance(host, dict) else None
    if hostname and hostname != "unknown":
        secrets.add(hostname)
    for text in _iter_strings(report):
        for url in _RTSP_URL.findall(text):
            raw = _raw_password(url)
            if raw and raw != _MASKED_PASSWORD:
                secrets.add(raw)
            try:
                decoded = parse_rtsp_url(url)["password"]
            except ValueError:
                decoded = None
            if decoded and decoded != _MASKED_PASSWORD:
                secrets.add(decoded)
    secrets.update(_collect_paths(report))
    return secrets


def _redact_text(text: str, hostname, paths) -> str:
    text = _RTSP_URL.sub(lambda match: redact_url(match.group(0)), text)
    if hostname:
        text = text.replace(hostname, HOSTNAME_PLACEHOLDER)
    for path in sorted(paths, key=len, reverse=True):
        text = text.replace(path, _basename(path))
    return text


def _redact_node(value, hostname, paths):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key == "hostname" and isinstance(item, str):
                cleaned[key] = HOSTNAME_PLACEHOLDER
            elif _is_path_key(key) and isinstance(item, str) and "/" in item:
                cleaned[key] = _basename(item)
            else:
                cleaned[key] = _redact_node(item, hostname, paths)
        return cleaned
    if isinstance(value, list):
        return [_redact_node(item, hostname, paths) for item in value]
    if isinstance(value, str):
        return _redact_text(value, hostname, paths)
    return value


def redact_report(report: dict) -> dict:
    """Return a redacted deep copy; the input report is left untouched."""
    host = report.get("host") if isinstance(report, dict) else None
    hostname = host.get("hostname") if isinstance(host, dict) else None
    if not hostname or hostname == "unknown":
        hostname = None
    return _redact_node(report, hostname, _collect_paths(report))


def find_leaks(texts, secrets) -> list:
    """Secrets still present in any of the given output texts."""
    return sorted(secret for secret in secrets
                  if secret and any(secret in text for text in texts))


def write_share_bundle(report: dict, zip_path: str, render_html_fn=render_html) -> None:
    """Redact, self-check, then write report.json + report.html as one zip.

    Raises ValueError before anything is written if a secret survives
    redaction; the message never contains the secret itself.
    ``render_html_fn`` picks the HTML renderer for the report kind; it
    defaults to the board renderer so existing callers are unchanged.
    """
    secrets = collect_secrets(report)
    cleaned = redact_report(report)
    json_text = json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n"
    html_text = render_html_fn(cleaned)
    leaks = find_leaks([json_text, html_text], secrets)
    if leaks:
        raise ValueError("redaction check failed: %d secret(s) still present" % len(leaks))
    with zipfile.ZipFile(Path(zip_path), "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("report.json", json_text)
        bundle.writestr("report.html", html_text)
