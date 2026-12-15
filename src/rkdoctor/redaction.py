"""Field-level redaction for shareable reports.

A report that leaves the board (support tickets, vendor mail, public
issues) must not carry the board's hostname or any RTSP password that
happened to land in a free-text field.  ``redact_report`` returns a
cleaned deep copy; ``write_share_bundle`` renders that copy as JSON +
HTML, verifies no collected secret survived, and only then writes a
single zip.  Nothing here mutates the original report.
"""

import json
from pathlib import Path
import re
import zipfile

from .report import render_html
from .rtsp_client import parse_rtsp_url, redact_url

HOSTNAME_PLACEHOLDER = "redacted-host"
_RTSP_URL = re.compile(r"rtsp://[^\s\"'<>\)\]]+")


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
    """Values that must not survive redaction: hostname + RTSP passwords."""
    secrets = set()
    host = report.get("host") if isinstance(report, dict) else None
    hostname = host.get("hostname") if isinstance(host, dict) else None
    if hostname and hostname != "unknown":
        secrets.add(hostname)
    for text in _iter_strings(report):
        for url in _RTSP_URL.findall(text):
            raw = _raw_password(url)
            if raw:
                secrets.add(raw)
            try:
                decoded = parse_rtsp_url(url)["password"]
            except ValueError:
                decoded = None
            if decoded:
                secrets.add(decoded)
    return secrets


def _redact_text(text: str, hostname) -> str:
    text = _RTSP_URL.sub(lambda match: redact_url(match.group(0)), text)
    if hostname:
        text = text.replace(hostname, HOSTNAME_PLACEHOLDER)
    return text


def _redact_node(value, hostname):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key == "hostname" and isinstance(item, str):
                cleaned[key] = HOSTNAME_PLACEHOLDER
            else:
                cleaned[key] = _redact_node(item, hostname)
        return cleaned
    if isinstance(value, list):
        return [_redact_node(item, hostname) for item in value]
    if isinstance(value, str):
        return _redact_text(value, hostname)
    return value


def redact_report(report: dict) -> dict:
    """Return a redacted deep copy; the input report is left untouched."""
    host = report.get("host") if isinstance(report, dict) else None
    hostname = host.get("hostname") if isinstance(host, dict) else None
    if not hostname or hostname == "unknown":
        hostname = None
    return _redact_node(report, hostname)


def find_leaks(texts, secrets) -> list:
    """Secrets still present in any of the given output texts."""
    return sorted(secret for secret in secrets
                  if secret and any(secret in text for text in texts))


def write_share_bundle(report: dict, zip_path: str) -> None:
    """Redact, self-check, then write report.json + report.html as one zip.

    Raises ValueError before anything is written if a secret survives
    redaction; the message never contains the secret itself.
    """
    secrets = collect_secrets(report)
    cleaned = redact_report(report)
    json_text = json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n"
    html_text = render_html(cleaned)
    leaks = find_leaks([json_text, html_text], secrets)
    if leaks:
        raise ValueError("redaction check failed: %d secret(s) still present" % len(leaks))
    with zipfile.ZipFile(Path(zip_path), "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("report.json", json_text)
        bundle.writestr("report.html", html_text)
