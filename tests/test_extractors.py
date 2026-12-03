import json

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.services.extractors import available_extractors, get_extractor
from app.services.extractors import mock as mock_module
from app.services.extractors.base import ExtractionError, ExtractionResult, Extractor
from app.services.extractors.live import LiveExtractor
from app.services.extractors.mock import MockExtractor

CATEGORIES = ["Meals", "Travel", "Lodging", "Office supplies", "Other"]


@pytest.fixture
def extractor():
    return MockExtractor(delay_seconds=0, fail=False)


def make_file(tmp_path, content: bytes, name: str = "receipt.bin"):
    path = tmp_path / name
    path.write_bytes(content)
    return path


def test_same_bytes_give_same_result(extractor, tmp_path):
    first = make_file(tmp_path, b"receipt one", "a.bin")
    copy = make_file(tmp_path, b"receipt one", "b.bin")  # different name, same bytes
    assert extractor.extract(first, CATEGORIES) == extractor.extract(first, CATEGORIES)
    assert extractor.extract(first, CATEGORIES) == extractor.extract(copy, CATEGORIES)


def test_different_bytes_give_different_results(extractor, tmp_path):
    one = extractor.extract(make_file(tmp_path, b"receipt one", "a.bin"), CATEGORIES)
    two = extractor.extract(make_file(tmp_path, b"receipt two", "b.bin"), CATEGORIES)
    assert one != two


def test_result_is_fully_populated(extractor, tmp_path):
    result = extractor.extract(make_file(tmp_path, b"x"), CATEGORIES)
    assert result.merchant
    assert result.purchase_date
    assert result.total_cents > 0
    assert len(result.currency) == 3
    assert len(result.line_items) >= 1

    scores = result.confidence
    assert len(scores["line_items"]) == len(result.line_items)
    top_level = [value for key, value in scores.items() if key != "line_items"]
    per_item = [value for item in scores["line_items"] for value in item.values()]
    assert all(0.0 <= score <= 1.0 for score in top_level + per_item)


def test_line_items_plus_tax_equal_total(extractor, tmp_path):
    results = [
        extractor.extract(make_file(tmp_path, f"receipt {i}".encode(), f"{i}.bin"), CATEGORIES)
        for i in range(200)
    ]
    for result in results:
        items_total = sum(item.amount_cents for item in result.line_items)
        assert len(result.line_items) >= 1
        assert items_total + (result.tax_cents or 0) == result.total_cents

    # The mock covers receipts with and without tax, and different numbers of items.
    assert any(r.tax_cents is None for r in results)
    assert any(r.tax_cents is not None for r in results)
    assert len({len(r.line_items) for r in results}) > 1


def test_categories_come_from_the_list_given(extractor, tmp_path):
    result = extractor.extract(make_file(tmp_path, b"x"), ["Meals", "Travel"])
    assert all(item.category in ("Meals", "Travel") for item in result.line_items)
    assert all("category" in scores for scores in result.confidence["line_items"])


def test_no_categories_given_means_no_category_guess(extractor, tmp_path):
    result = extractor.extract(make_file(tmp_path, b"x"), [])
    assert all(item.category is None for item in result.line_items)
    assert all("category" not in scores for scores in result.confidence["line_items"])


def test_fail_flag_raises_extraction_error(tmp_path):
    failing = MockExtractor(delay_seconds=0, fail=True)
    with pytest.raises(ExtractionError):
        failing.extract(make_file(tmp_path, b"x"), CATEGORIES)


def test_unreadable_file_raises_extraction_error(extractor, tmp_path):
    with pytest.raises(ExtractionError):
        extractor.extract(tmp_path / "missing.bin", CATEGORIES)


def test_delay_is_applied(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr(mock_module.time, "sleep", sleeps.append)
    MockExtractor(delay_seconds=0.25, fail=False).extract(make_file(tmp_path, b"x"), CATEGORIES)
    assert sleeps == [0.25]


def test_result_can_be_stored_as_json_and_read_back(extractor, tmp_path):
    result = extractor.extract(make_file(tmp_path, b"x"), CATEGORIES)
    stored = json.loads(json.dumps(result.model_dump(mode="json")))
    assert stored["purchase_date"] == result.purchase_date.isoformat()
    assert ExtractionResult(**stored) == result


@pytest.mark.parametrize("code", ["usd", "US", "USDX", "12$"])
def test_currency_must_be_three_capital_letters(code):
    with pytest.raises(ValidationError):
        ExtractionResult(currency=code)


def test_interface_cannot_be_used_directly():
    with pytest.raises(TypeError):
        Extractor()


def test_factory_returns_the_mock(monkeypatch):
    monkeypatch.setattr(settings, "extractor", "mock")
    assert isinstance(get_extractor(), MockExtractor)


def test_factory_passes_the_mock_settings_through(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "extractor", "mock")
    monkeypatch.setattr(settings, "mock_delay_seconds", 0)
    monkeypatch.setattr(settings, "mock_fail", True)
    with pytest.raises(ExtractionError):
        get_extractor().extract(make_file(tmp_path, b"x"), CATEGORIES)


def test_factory_returns_the_live_extractor_with_its_settings(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", " secret-key ")
    monkeypatch.setattr(settings, "gemini_model", "some-model")
    monkeypatch.setattr(settings, "gemini_timeout_seconds", 12.5)

    extractor = get_extractor("gemini")

    assert isinstance(extractor, LiveExtractor)
    assert (extractor.api_key, extractor.model, extractor.read_timeout_seconds) == ("secret-key", "some-model", 12.5)


def test_factory_live_without_a_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "  ")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        get_extractor("gemini")


def test_factory_name_wins_over_the_default(monkeypatch):
    monkeypatch.setattr(settings, "extractor", "mock")
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    assert isinstance(get_extractor("gemini"), LiveExtractor)
    monkeypatch.setattr(settings, "extractor", "gemini")
    assert isinstance(get_extractor("mock"), MockExtractor)
    assert isinstance(get_extractor(), LiveExtractor)  # no name: the EXTRACTOR default


def test_factory_rejects_an_unknown_name():
    with pytest.raises(ValueError, match="Unknown extractor"):
        get_extractor("ollama")


def test_live_is_offered_only_when_a_key_is_set(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert available_extractors() == ["mock"]
    monkeypatch.setattr(settings, "gemini_api_key", "   ")
    assert available_extractors() == ["mock"]
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    assert available_extractors() == ["mock", "gemini"]


def test_extraction_error_carries_a_code_and_defaults_to_failed():
    assert ExtractionError("boom").code == "failed"
    assert str(ExtractionError("boom", code="timeout")) == "boom"
    assert ExtractionError("boom", code="timeout").code == "timeout"


def test_live_extractor_settings_defaults(monkeypatch):
    for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_TIMEOUT_SECONDS", "EXTRACTOR"):
        monkeypatch.delenv(name, raising=False)
    fresh = Settings(_env_file=None)
    assert fresh.extractor == "mock"
    assert fresh.gemini_api_key == ""
    assert fresh.gemini_model == "gemini-3.5-flash-lite"
    assert fresh.gemini_timeout_seconds == 60.0


def test_the_live_extractor_setting_without_a_key_stops_startup(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(_env_file=None, extractor="gemini")
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(_env_file=None, extractor="gemini", gemini_api_key="   ")


def test_the_live_extractor_setting_with_a_key_is_accepted(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert Settings(_env_file=None, extractor="gemini").extractor == "gemini"


def test_ollama_is_no_longer_a_valid_extractor_setting():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, extractor="ollama")


@pytest.mark.parametrize("value", ["0", "-5", "abc"])
def test_a_bad_gemini_timeout_stops_startup(monkeypatch, value):
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_mock_settings_defaults(monkeypatch):
    monkeypatch.delenv("MOCK_FAIL", raising=False)
    monkeypatch.delenv("MOCK_DELAY_SECONDS", raising=False)
    fresh = Settings(_env_file=None)
    assert fresh.mock_fail is False
    assert fresh.mock_delay_seconds == 4.0


def test_mock_fail_env_var_is_read(monkeypatch):
    monkeypatch.setenv("MOCK_FAIL", "true")
    assert Settings(_env_file=None).mock_fail is True
