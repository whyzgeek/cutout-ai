"""Secrets: detect-secrets (Yelp, Apache-2.0), its default plugins and filters."""

from __future__ import annotations

import itertools
import re
import tempfile
import threading
from importlib.metadata import version
from pathlib import Path

from detect_secrets.core.secrets_collection import SecretsCollection
from detect_secrets.settings import default_settings

from cutout.detect import Finding

# detect-secrets keeps its plugin settings process-wide and `default_settings()` swaps them in and out, so two
# scans at once (parallel delegates) could leave one scanning with no plugins: it would find nothing.
_SETTINGS = threading.Lock()
LINE = re.compile(
    r"[^\r\n]*(?:\r\n|\r|\n|$)"
)  # how Python's text mode splits lines (detect-secrets reads so)


class SecretsDetector:
    def __init__(self, scratch: Path) -> None:
        self.label = f"detect-secrets {version('detect-secrets')}"
        self.scratch = scratch  # private: the text holds real values

    def scan(self, name: str, text: str) -> list[Finding]:
        """detect-secrets scans a file, and its filters look at the name: so the exact text that would cross
        is written under that name in Cutout's private scratch folder, scanned, and removed."""
        self.scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="scan-", dir=self.scratch) as tmp:
            path = Path(tmp) / (Path(name).name or "text.txt")
            path.write_text(text, encoding="utf-8", newline="")
            with _SETTINGS, default_settings():
                found = SecretsCollection()
                found.scan_file(str(path))
        lines = [m.group(0) for m in LINE.finditer(text) if m.group(0)]
        starts = [0, *itertools.accumulate(len(line) for line in lines)]
        findings = []
        for secrets in found.data.values():
            for s in secrets:
                n = s.line_number - 1
                if not 0 <= n < len(lines):
                    findings.append(Finding("SECRET", 0, len(text)))  # where is unknown: keep the finding
                    continue
                value = s.secret_value or ""
                at = lines[n].find(value) if value else -1
                if at >= 0:
                    findings.append(Finding("SECRET", starts[n] + at, starts[n] + at + len(value)))
                else:
                    findings.append(Finding("SECRET", starts[n], starts[n + 1]))  # the whole line
        return findings
