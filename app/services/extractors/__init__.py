"""Picks the extractor: by name (a per-upload choice), or the one named by the EXTRACTOR env var."""

from app.config import settings
from app.services.extractors.base import Extractor
from app.services.extractors.live import LiveExtractor
from app.services.extractors.mock import MockExtractor

GEMINI_NAME = "gemini"  # the value of EXTRACTOR and of the upload page choice; other live readers would get their own
MOCK_LABEL = "Mock (demo data, the receipt is not read)"


def available_extractors() -> list[str]:
    """The names the upload page may offer. Mock always; gemini only when a Gemini key is set."""
    return ["mock", GEMINI_NAME] if settings.gemini_api_key.strip() else ["mock"]


def get_extractor(name: str | None = None) -> Extractor:
    name = name or settings.extractor
    if name == "mock":
        return MockExtractor(
            delay_seconds=settings.mock_delay_seconds,
            fail=settings.mock_fail,
        )
    if name == GEMINI_NAME:
        if not settings.gemini_api_key.strip():
            raise ValueError("The gemini extractor needs GEMINI_API_KEY to be set.")
        return LiveExtractor(
            api_key=settings.gemini_api_key.strip(),
            model=settings.gemini_model,
            read_timeout_seconds=settings.gemini_timeout_seconds,
        )
    raise ValueError(f"Unknown extractor: {name!r}")


def extractor_label(name: str) -> str:
    """The text on the upload page's choice. The Gemini label names the model, so employees can see which one reads."""
    if name == GEMINI_NAME:
        return f"Gemini ({settings.gemini_model})"
    return MOCK_LABEL
