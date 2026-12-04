"""The live extractor against the REAL Gemini service, on the synthetic receipts. Skipped unless you switch it on:

    cmd, from the repo folder, with the venv active:
        set GEMINI_API_KEY=your-key
        set GEMINI_LIVE=1
        pytest tests\\test_live_real.py -s

It sends the 18 synthetic receipts (invented content only; free-tier data may be used by Google) and spends 18 of
the free tier's requests. It keeps at least 3 seconds between call starts to stay under 15 requests per minute, and retries a busy (503) or rate-limited (429) answer twice after 20 seconds. A receipt only has to match on
the fields listed in its "must" list in ground_truth.json (the hard ones, such as the faded and blurry
receipts, are judged on fewer fields). With -s it prints a table of what was read for every receipt.
"""

import json
import os
import time
from datetime import date
from pathlib import Path

import pytest

from app.config import settings
from app.services.extractors.base import ExtractionError
from app.services.extractors.live import LiveExtractor

pytestmark = pytest.mark.skipif(
    os.environ.get("GEMINI_LIVE") != "1" or not os.environ.get("GEMINI_API_KEY", "").strip(),
    reason="set GEMINI_LIVE=1 and GEMINI_API_KEY to run the tests that call the real Gemini service",
)

RECEIPTS = Path(__file__).parent / "receipts"
TRUTH = json.loads((RECEIPTS / "ground_truth.json").read_text(encoding="utf-8"))
CATEGORIES = ["Meals", "Travel", "Lodging", "Office supplies", "Other"]
SECONDS_BETWEEN_CALL_STARTS = 3  # a call takes a few seconds itself, so this stays at or under the free tier's 15 a minute
RETRY_WAIT_SECONDS = 20  # after a busy or unavailable answer (the service sometimes says "high demand")
RETRIES = 2
_last_call_started = [0.0]


def read_with_pacing(extractor, name):
    """Wait until 3 seconds after the previous call began (no wait for the first call), then read. A 503 or a 429 is
    the service being busy, not a wrong answer, so those are retried twice; a real wrong answer is not retried."""
    for attempt in range(RETRIES + 1):
        wait = _last_call_started[0] + SECONDS_BETWEEN_CALL_STARTS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call_started[0] = time.monotonic()
        try:
            return extractor.extract(RECEIPTS / name, CATEGORIES)
        except ExtractionError as error:
            if error.code not in ("unavailable", "rate_limited") or attempt == RETRIES:
                raise
            print(f"\n{name}: {error.code}, waiting {RETRY_WAIT_SECONDS}s and trying again ({attempt + 1}/{RETRIES})")
            time.sleep(RETRY_WAIT_SECONDS)


def matches(field, result, expected):
    if field == "merchant":
        return (result.merchant or "").casefold() == expected["merchant"].casefold()
    if field == "purchase_date":
        return result.purchase_date == date.fromisoformat(expected["purchase_date"])
    if field == "line_items_cents":
        return sorted(i.amount_cents for i in result.line_items) == sorted(expected["line_items_cents"])
    return getattr(result, field) == expected[field]


@pytest.mark.parametrize("name", sorted(TRUTH))
def test_real_gemini_reads_the_receipt(name):
    expected = TRUTH[name]
    extractor = LiveExtractor(os.environ["GEMINI_API_KEY"].strip(), settings.gemini_model, settings.gemini_timeout_seconds)

    if expected.get("expect_failure"):
        try:
            result = read_with_pacing(extractor, name)
        except ExtractionError as error:
            print(f"\n{name}: failed as expected ({error.code}: {error})")
            return
        print(f"\n{name}: no failure; read {result.model_dump(mode='json')}")
        assert result.total_cents is None, "a mountain drawing should not produce a total"
        return

    result = read_with_pacing(extractor, name)
    got = result.model_dump(mode="json")
    print(f"\n{name}\n  read:     {got}\n  expected: { {k: v for k, v in expected.items() if k not in ('must', 'notes')} }")
    wrong = [field for field in expected["must"] if not matches(field, result, expected)]
    assert not wrong, f"{name}: these fields did not match the ground truth: {wrong}"
