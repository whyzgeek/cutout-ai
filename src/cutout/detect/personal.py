"""Personal data: Presidio (Microsoft, MIT) with a spaCy model for names, plus its pattern recognisers.

Tuned for code (measured on this repo, 2026-11-30): URL, date, IP, organisation, location and NRP recognisers
are off, because they fire on identifiers all over source code. Names (`PERSON`) count only when they look
like a full name, two to four capitalised words, for the same reason.
"""

from __future__ import annotations

import re
import warnings
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from cutout.detect import DetectorUnavailable, Finding

ENTITIES = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "IBAN_CODE", "CREDIT_CARD", "US_SSN"]
THRESHOLD = 0.4
_WORD = r"[A-Z][a-z]+(?:[-'\u2019][A-Z]?[a-z]+)*"  # Okonkwo-Lindqvist, O'Brien
FULL_NAME = re.compile(rf"{_WORD}(?: {_WORD}){{1,3}}")
# International layouts Presidio's validating recogniser skips (invalid or unusual numbers): a + and a country
# code, then digit groups; 8 to 15 digits in all.
PHONE_LAYOUT = r"(?<![\w+])\+\d{1,3}(?:[ .-]\(?\d{1,5}\)?){1,5}(?![\w-])"
PHONE_DIGITS = range(8, 16)


def install_hint(spacy_model: str) -> str:
    """What to do when the spaCy model isn't installed (it isn't a dependency: it isn't on PyPI)."""
    return (
        f"the spaCy model {spacy_model} isn't installed, so names can't be found: install it in Cutout's "
        f"environment with `python -m spacy download {spacy_model}` (`cutout init` offers to), or take "
        '"presidio" out of [detectors] use'
    )


class PersonalDataDetector:
    def __init__(self, spacy_model: str) -> None:
        self.spacy_model = spacy_model
        try:
            model_version = version(spacy_model)
        except PackageNotFoundError:
            raise DetectorUnavailable(install_hint(spacy_model)) from None
        self.label = f"presidio {version('presidio-analyzer')} ({spacy_model} {model_version})"
        self._engine: Any = None

    def _analyzer(self) -> Any:
        if self._engine is None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                from presidio_analyzer import AnalyzerEngine
                from presidio_analyzer.nlp_engine import NlpEngineProvider

                nlp = NlpEngineProvider(
                    nlp_configuration={
                        "nlp_engine_name": "spacy",
                        "models": [{"lang_code": "en", "model_name": self.spacy_model}],
                    }
                ).create_engine()
                from presidio_analyzer import Pattern, PatternRecognizer

                self._engine = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
                self._engine.registry.add_recognizer(
                    PatternRecognizer(
                        supported_entity="PHONE_NUMBER",
                        name="InternationalPhoneLayout",
                        patterns=[Pattern("international phone layout", PHONE_LAYOUT, 0.5)],
                    )
                )
        return self._engine

    def scan(self, name: str, text: str) -> list[Finding]:
        results = self._analyzer().analyze(
            text=text, language="en", entities=ENTITIES, score_threshold=THRESHOLD
        )
        return [
            Finding(r.entity_type, r.start, r.end)
            for r in results
            if _plausible(r.entity_type, text[r.start : r.end])
        ]


def _plausible(kind: str, value: str) -> bool:
    if kind == "PERSON":
        return FULL_NAME.fullmatch(value) is not None
    if kind == "PHONE_NUMBER":
        return sum(c.isdigit() for c in value) in PHONE_DIGITS
    return True
