"""Pluggable detectors for the sensitivity map (D20).

A detector finds typed entities in a file's text: `SECRET`, `PERSON`, `EMAIL_ADDRESS` and so on. The defaults
are detect-secrets for secrets and Presidio (with a spaCy model) for personal data, chosen after a comparison
on planted canaries informed by LLM-Redactor (arXiv 2604.12064).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from cutout.config import DetectorsSection


class DetectorUnavailable(RuntimeError):
    """A configured detector can't run here; the message says how to fix it."""


@dataclass(frozen=True)
class Finding:
    kind: str  # the entity type: SECRET, PERSON, EMAIL_ADDRESS, ...
    start: int  # character offsets in the text
    end: int


class Detector(Protocol):
    @property
    def label(self) -> str:
        """Name and version, recorded with the map."""
        ...

    def scan(self, name: str, text: str) -> list[Finding]:
        """Findings in `text`; `name` is the file name it comes from (some rules look at it)."""
        ...


def _secrets(section: DetectorsSection, scratch: Path) -> Detector:
    from cutout.detect.secrets import SecretsDetector

    return SecretsDetector(scratch)


def _personal(section: DetectorsSection, scratch: Path) -> Detector:
    from cutout.detect.personal import PersonalDataDetector

    return PersonalDataDetector(section.spacy_model)


# One entry per detector; its name must also be in config.DetectorName. Imported lazily: they're heavy.
REGISTRY: dict[str, Callable[[DetectorsSection, Path], Detector]] = {
    "detect-secrets": _secrets,
    "presidio": _personal,
}


def build(section: DetectorsSection, scratch: Path) -> Sequence[Detector]:
    """The configured detectors, in order. `scratch`: a private folder for detectors that read files."""
    return [REGISTRY[name](section, scratch) for name in section.use]
