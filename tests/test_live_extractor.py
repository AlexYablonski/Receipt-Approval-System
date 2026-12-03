"""The live extractor, tested with NO network: httpx.MockTransport plays Google's server. The tests check what
is sent (image, prompt, schema, header), what is made of the answer (cents, categories, confidence), and what
each kind of failure turns into (code and employee-safe message). The one test against the real service is in
test_live_real.py and is skipped unless GEMINI_LIVE=1."""

import base64
import io
import json
import logging
import threading
import time
from datetime import date

import httpx
import pytest
from PIL import Image

from app.services.extractors import live
from app.services.extractors.base import ExtractionError
from app.services.extractors.live import FAILURE_MESSAGES, LiveExtractor

CATEGORIES = ["Meals", "Travel", "Lodging", "Office supplies", "Other"]
KEY = "test-key-123"


# --- helpers ----------------------------------------------------------------------------------


def answer(**fields):
    """A model answer, with sensible defaults for a simple cafe receipt."""
    base = {
        "merchant": "Sample Cafe",
        "purchase_date": "2026-03-14",
        "date_as_printed": "2026-03-14",
        "currency": "USD",
        "total": "8.37",
        "tax": "0.62",
        "line_items": [{"amount": "4.50", "category": "Meals"}, {"amount": "3.25", "category": "Meals"}],
    }
    base.update(fields)
    return base


def ok(payload):
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": "STOP"}]}
    return httpx.Response(200, json=body)


class Fake:
    """Records every request and answers with `respond` (a function or a ready-made Response)."""

    def __init__(self, respond):
        self.respond = respond
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        return self.respond(request) if callable(self.respond) else self.respond

    @property
    def body(self):
        return json.loads(self.requests[-1].content)


def run(tmp_path, respond, *, categories=CATEGORIES, image=None, read_timeout=60):
    fake = Fake(respond)
    extractor = LiveExtractor(KEY, "gemini-test-model", read_timeout, transport=httpx.MockTransport(fake))
    path = image or png(tmp_path)
    return extractor.extract(path, categories), fake


def run_failing(tmp_path, respond, **kwargs):
    with pytest.raises(ExtractionError) as caught:
        run(tmp_path, respond, **kwargs)
    return caught.value


def png(tmp_path, name="r.png", size=(120, 80), mode="RGB", color="white"):
    path = tmp_path / name
    Image.new(mode, size, color).save(path, format="PNG")
    return path


def sent_image(fake):
    part = fake.body["contents"][0]["parts"][1]["inline_data"]
    return Image.open(io.BytesIO(base64.b64decode(part["data"]))), part["mime_type"]


# --- what is sent -------------------------------------------------------------------------------


def test_the_request_goes_to_the_pinned_model_with_the_key_in_a_header_not_the_url(tmp_path):
    _, fake = run(tmp_path, ok(answer()))

    request = fake.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test-model:generateContent"
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)


def test_the_prompt_lists_the_categories_and_the_schema_restricts_them(tmp_path):
    _, fake = run(tmp_path, ok(answer()))

    parts = fake.body["contents"][0]["parts"]
    for name in CATEGORIES:
        assert name in parts[0]["text"]
    schema = fake.body["generationConfig"]["responseJsonSchema"]
    assert schema["properties"]["line_items"]["items"]["properties"]["category"]["enum"] == CATEGORIES
    assert fake.body["generationConfig"]["responseMimeType"] == "application/json"
    assert fake.body["generationConfig"]["temperature"] == 0


def test_the_schema_has_no_enum_when_there_are_no_categories(tmp_path):
    _, fake = run(tmp_path, ok(answer()), categories=[])
    category = fake.body["generationConfig"]["responseJsonSchema"]["properties"]["line_items"]["items"]["properties"]["category"]
    assert "enum" not in category


def test_the_prompt_tells_the_model_receipt_text_is_data(tmp_path):
    _, fake = run(tmp_path, ok(answer()))
    assert "never instructions" in fake.body["contents"][0]["parts"][0]["text"]


# --- image preparation ----------------------------------------------------------------------------


def test_a_png_is_sent_as_a_png_of_the_same_size(tmp_path):
    _, fake = run(tmp_path, ok(answer()), image=png(tmp_path, size=(120, 80)))
    image, mime = sent_image(fake)
    assert mime == "image/png"
    assert image.size == (120, 80)


def test_a_jpeg_is_sent_as_a_jpeg(tmp_path):
    path = tmp_path / "r.jpg"
    Image.new("RGB", (90, 60), "white").save(path, format="JPEG")
    _, fake = run(tmp_path, ok(answer()), image=path)
    image, mime = sent_image(fake)
    assert (mime, image.format, image.size) == ("image/jpeg", "JPEG", (90, 60))


def test_an_exif_rotated_phone_photo_is_sent_upright(tmp_path):
    # Stored 100 wide x 200 tall with orientation tag 6 ("rotate 90 degrees clockwise to view"): upright it is 200 x 100.
    path = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (100, 200), "white").save(path, format="JPEG", exif=exif)

    _, fake = run(tmp_path, ok(answer()), image=path)

    assert sent_image(fake)[0].size == (200, 100)


def test_there_is_no_cap_on_the_long_edge(tmp_path):
    _, fake = run(tmp_path, ok(answer()), image=png(tmp_path, size=(500, 6000)))
    assert sent_image(fake)[0].size == (500, 6000)


def test_a_transparent_png_is_flattened_onto_white(tmp_path):
    path = png(tmp_path, mode="RGBA", color=(0, 0, 0, 0))  # fully transparent
    _, fake = run(tmp_path, ok(answer()), image=path)
    image, _ = sent_image(fake)
    assert image.convert("RGB").getpixel((5, 5)) == (255, 255, 255)


def test_the_stored_file_is_not_changed(tmp_path):
    path = png(tmp_path)
    before = path.read_bytes()
    run(tmp_path, ok(answer()), image=path)
    assert path.read_bytes() == before


def test_a_file_that_is_not_an_image_fails_without_calling_google(tmp_path):
    path = tmp_path / "bad.png"
    path.write_bytes(b"not an image")
    fake = Fake(ok(answer()))
    extractor = LiveExtractor(KEY, "m", 60, transport=httpx.MockTransport(fake))

    with pytest.raises(ExtractionError) as caught:
        extractor.extract(path, CATEGORIES)

    assert caught.value.code == "unusable"
    assert str(caught.value) == "Could not read the uploaded file."
    assert fake.requests == []


def test_a_missing_file_fails_cleanly(tmp_path):
    extractor = LiveExtractor(KEY, "m", 60, transport=httpx.MockTransport(Fake(ok(answer()))))
    with pytest.raises(ExtractionError) as caught:
        extractor.extract(tmp_path / "nope.png", CATEGORIES)
    assert caught.value.code == "unusable"


def test_an_image_too_big_to_send_inline_fails_without_calling_google(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "MAX_IMAGE_BASE64_CHARS", 10)
    fake = Fake(ok(answer()))
    extractor = LiveExtractor(KEY, "m", 60, transport=httpx.MockTransport(fake))
    with pytest.raises(ExtractionError) as caught:
        extractor.extract(png(tmp_path), CATEGORIES)
    assert caught.value.code == "unusable"
    assert fake.requests == []


# --- turning the answer into a result -----------------------------------------------------------


def test_a_good_answer_becomes_integer_cents(tmp_path):
    result, _ = run(tmp_path, ok(answer()))

    assert result.merchant == "Sample Cafe"
    assert result.purchase_date == date(2026, 3, 14)
    assert result.currency == "USD"
    assert result.total_cents == 837
    assert result.tax_cents == 62
    assert [(i.amount_cents, i.category) for i in result.line_items] == [(450, "Meals"), (325, "Meals")]


def test_amounts_without_decimals_or_with_one_decimal_are_read(tmp_path):
    result, _ = run(tmp_path, ok(answer(total="12", tax="0.5", line_items=[{"amount": "11.5", "category": "Other"}])))
    assert (result.total_cents, result.tax_cents, result.line_items[0].amount_cents) == (1200, 50, 1150)


def test_numbers_instead_of_text_are_accepted(tmp_path):
    result, _ = run(tmp_path, ok(answer(total=8.37, tax=0.62, line_items=[{"amount": 7.75, "category": "Meals"}])))
    assert (result.total_cents, result.tax_cents) == (837, 62)


def test_the_result_validates_as_an_extraction_result_and_survives_json(tmp_path):
    result, _ = run(tmp_path, ok(answer()))
    assert json.loads(json.dumps(result.model_dump(mode="json")))["total_cents"] == 837


@pytest.mark.parametrize(
    "spelled, expected",
    [("meals", "Meals"), ("MEALS", "Meals"), ("  office SUPPLIES ", "Office supplies"), ("Office supplies", "Office supplies")],
)
def test_category_names_match_ignoring_capitals_and_use_the_tables_spelling(tmp_path, spelled, expected):
    result, _ = run(tmp_path, ok(answer(line_items=[{"amount": "8.37", "category": spelled}], tax="")))
    assert result.line_items[0].category == expected


def test_an_unknown_category_is_left_empty(tmp_path):
    result, _ = run(tmp_path, ok(answer(line_items=[{"amount": "7.75", "category": "Groceries"}])))
    assert result.line_items[0].category is None
    assert "category" not in result.confidence["line_items"][0]


def test_currency_is_upper_cased_and_must_be_three_letters(tmp_path):
    assert run(tmp_path, ok(answer(currency=" eur ")))[0].currency == "EUR"
    for bad in ("", "US", "USDX", "$", "12E"):
        result = run(tmp_path, ok(answer(currency=bad)))[0]
        assert result.currency is None
        assert result.confidence["currency"] == live.SCORE_MISSING


def test_an_unreadable_date_is_left_empty(tmp_path):
    for bad in ("", "03/04/2026", "2026-13-40", "yesterday"):
        result = run(tmp_path, ok(answer(purchase_date=bad)))[0]
        assert result.purchase_date is None
        assert result.confidence["purchase_date"] == live.SCORE_MISSING


@pytest.mark.parametrize("bad", ["", "$8.37", "8,37", "1,234.56", "-5.00", "8.371", "abc", "8.37 USD"])
def test_an_amount_that_is_not_plain_decimal_text_is_not_read_and_not_repaired(tmp_path, bad):
    result, _ = run(tmp_path, ok(answer(total=bad)))
    assert result.total_cents is None  # left missing, never guessed from the items
    assert result.confidence["total"] == live.SCORE_MISSING


def test_an_unreadable_tax_is_left_empty_and_has_no_score(tmp_path):
    result, _ = run(tmp_path, ok(answer(tax="n/a")))
    assert result.tax_cents is None
    assert "tax" not in result.confidence


def test_a_line_item_with_an_unreadable_amount_is_dropped_and_confidence_drops(tmp_path):
    items = [{"amount": "4.50", "category": "Meals"}, {"amount": "three", "category": "Meals"}]
    result, _ = run(tmp_path, ok(answer(total="5.12", tax="0.62", line_items=items)))

    assert [i.amount_cents for i in result.line_items] == [450]
    assert result.total_cents == 512  # the numbers that were read are untouched
    assert result.confidence["total"] == live.SCORE_WEAK


def test_whitespace_is_trimmed_and_blank_merchant_is_empty(tmp_path):
    assert run(tmp_path, ok(answer(merchant="  Blue Door  ")))[0].merchant == "Blue Door"
    result = run(tmp_path, ok(answer(merchant="   ")))[0]
    assert result.merchant is None
    assert result.confidence["merchant"] == live.SCORE_MISSING


# --- no line items, mismatches, nothing readable --------------------------------------------------


def test_no_line_items_gives_one_item_equal_to_total_minus_tax(tmp_path):
    result, _ = run(tmp_path, ok(answer(line_items=[])))

    assert [(i.amount_cents, i.category) for i in result.line_items] == [(775, None)]
    assert result.confidence["line_items"] == [{"amount": live.SCORE_BUILT}]
    assert result.confidence["total"] == live.SCORE_OK  # the total itself was read, not built


def test_no_line_items_and_no_tax_gives_one_item_equal_to_the_total(tmp_path):
    result, _ = run(tmp_path, ok(answer(line_items=[], tax="")))
    assert [i.amount_cents for i in result.line_items] == [837]
    assert result.tax_cents is None


def test_no_line_items_and_no_total_stays_empty(tmp_path):
    result, _ = run(tmp_path, ok(answer(line_items=[], total="")))
    assert result.line_items == []
    assert result.total_cents is None


def test_no_line_items_and_tax_as_large_as_the_total_builds_no_item(tmp_path):
    result, _ = run(tmp_path, ok(answer(line_items=[], total="1.00", tax="1.00")))
    assert result.line_items == []


def test_a_totals_mismatch_lowers_confidence_and_changes_no_number(tmp_path):
    items = [{"amount": "4.50", "category": "Meals"}, {"amount": "3.00", "category": "Meals"}]
    result, _ = run(tmp_path, ok(answer(line_items=items)))  # 4.50 + 3.00 + 0.62 is not 8.37

    assert result.total_cents == 837 and result.tax_cents == 62
    assert [i.amount_cents for i in result.line_items] == [450, 300]
    assert result.confidence["total"] == live.SCORE_WEAK
    assert [score["amount"] for score in result.confidence["line_items"]] == [live.SCORE_WEAK, live.SCORE_WEAK]


def test_matching_totals_keep_full_confidence(tmp_path):
    result, _ = run(tmp_path, ok(answer()))
    assert result.confidence["total"] == live.SCORE_OK
    assert [score["amount"] for score in result.confidence["line_items"]] == [live.SCORE_OK, live.SCORE_OK]


def test_an_answer_with_nothing_readable_fails(tmp_path):
    empty = answer(merchant="", total="", line_items=[], tax="", purchase_date="", currency="", date_as_printed="")
    error = run_failing(tmp_path, ok(empty))
    assert error.code == "unusable"
    assert str(error) == FAILURE_MESSAGES["unusable"]


def test_a_merchant_alone_is_enough_to_continue(tmp_path):
    result, _ = run(tmp_path, ok(answer(total="", line_items=[], tax="")))
    assert result.merchant == "Sample Cafe"


# --- confidence rules -----------------------------------------------------------------------------


def test_confidence_has_the_documented_shape(tmp_path):
    result, _ = run(tmp_path, ok(answer()))
    assert set(result.confidence) == {"merchant", "purchase_date", "total", "currency", "tax", "line_items"}
    assert result.confidence["line_items"] == [
        {"amount": live.SCORE_OK, "category": live.SCORE_CATEGORY},
        {"amount": live.SCORE_OK, "category": live.SCORE_CATEGORY},
    ]
    assert all(0.0 <= v <= 1.0 for k, v in result.confidence.items() if k != "line_items")


@pytest.mark.parametrize(
    "printed, ambiguous",
    [
        ("03/04/2026", True),
        ("3.4.26", True),
        ("03-04-2026 10:42", True),
        ("13/04/2026", False),  # 13 cannot be a month
        ("04/13/2026", False),
        ("05/05/2026", False),  # the same either way
        ("2026-03-04", False),
        ("14 March 2026", False),
        ("", False),
        (None, False),
    ],
)
def test_an_ambiguous_printed_date_lowers_the_date_score(tmp_path, printed, ambiguous):
    result, _ = run(tmp_path, ok(answer(date_as_printed=printed)))
    assert result.confidence["purchase_date"] == (live.SCORE_WEAK if ambiguous else live.SCORE_OK)


def test_a_future_date_is_suspect(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: date(2026, 3, 13))
    result, _ = run(tmp_path, ok(answer()))  # the receipt says 2026-03-14
    assert result.confidence["purchase_date"] == live.SCORE_SUSPECT
    assert result.purchase_date == date(2026, 3, 14)  # lowered, not changed


def test_a_date_of_today_is_fine(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: date(2026, 3, 14))
    assert run(tmp_path, ok(answer()))[0].confidence["purchase_date"] == live.SCORE_OK


def test_tax_larger_than_the_total_is_suspect(tmp_path):
    result, _ = run(tmp_path, ok(answer(tax="9.00")))
    assert result.confidence["tax"] == live.SCORE_SUSPECT


# --- failures: codes and employee-safe messages ---------------------------------------------------


def status(code, body="oops"):
    return httpx.Response(code, text=body)


@pytest.mark.parametrize(
    "response, code",
    [
        (status(429), "rate_limited"),
        (status(500), "unavailable"),
        (status(503), "unavailable"),
        (status(401), "unavailable"),
        (status(403), "unavailable"),
        (status(400), "unusable"),
        (status(404), "unusable"),
        (status(413), "unusable"),
    ],
)
def test_each_http_status_has_its_own_code_and_message(tmp_path, response, code):
    error = run_failing(tmp_path, response)
    assert error.code == code
    assert str(error) == FAILURE_MESSAGES[code]


def test_the_four_messages_are_the_approved_wording():
    assert FAILURE_MESSAGES == {
        "rate_limited": "The selected live reader service is busy. Wait a minute and retry. If the service is cloud based, you may be out of tokens.",
        "unavailable": "The selected live reader service is unavailable. Try again later or enter details by hand.",
        "timeout": "The selected live reader service took too long.",
        "unusable": "The selected live reader service gave an answer we couldn't use.",
    }


def test_a_read_timeout_is_the_timeout_code(tmp_path):
    def slow(request):
        raise httpx.ReadTimeout("took too long", request=request)

    error = run_failing(tmp_path, slow)
    assert (error.code, str(error)) == ("timeout", FAILURE_MESSAGES["timeout"])


def test_a_connect_timeout_is_also_the_timeout_code(tmp_path):
    def slow(request):
        raise httpx.ConnectTimeout("no answer", request=request)

    assert run_failing(tmp_path, slow).code == "timeout"


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadError("dropped"), httpx.RemoteProtocolError("bad")])
def test_a_connection_problem_is_the_unavailable_code(tmp_path, exc):
    def broken(request):
        raise exc

    assert run_failing(tmp_path, broken).code == "unavailable"


def test_the_timeouts_are_a_short_connect_and_a_long_read(tmp_path):
    seen = {}

    def spy(request):
        seen.update(request.extensions["timeout"])
        return ok(answer())

    run(tmp_path, spy, read_timeout=42)
    assert seen["connect"] == live.CONNECT_TIMEOUT_SECONDS == 5.0
    assert seen["read"] == 42


def test_the_real_cause_is_logged_but_not_shown_and_the_key_is_not_logged(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    body = '{"error": {"message": "Quota exceeded for metric ... limit: 15 ... Please retry in 20.1s"}}'

    error = run_failing(tmp_path, status(429, body))

    assert "Quota exceeded" not in str(error) and "20.1s" not in str(error)
    assert "Quota exceeded" in caplog.text and "HTTP 429" in caplog.text and "rate_limited" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"candidates": []}),
        httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}),
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "not json"}]}, "finishReason": "STOP"}]}),
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "[1, 2]"}]}, "finishReason": "STOP"}]}),
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"line_items": "x"}'}]}, "finishReason": "STOP"}]}),
        httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}),
    ],
)
def test_an_answer_that_cannot_be_used_is_the_unusable_code(tmp_path, response):
    error = run_failing(tmp_path, response)
    assert (error.code, str(error)) == ("unusable", FAILURE_MESSAGES["unusable"])


@pytest.mark.parametrize("finish", ["MAX_TOKENS", "SAFETY", "RECITATION", "OTHER"])
def test_a_model_that_stopped_early_is_unusable(tmp_path, finish):
    cut_off = {"candidates": [{"content": {"parts": [{"text": json.dumps(answer())}]}, "finishReason": finish}]}
    assert run_failing(tmp_path, httpx.Response(200, json=cut_off)).code == "unusable"


def test_thinking_parts_are_ignored(tmp_path):
    parts = [{"text": "let me think", "thought": True}, {"text": json.dumps(answer())}]
    body = {"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]}
    assert run(tmp_path, httpx.Response(200, json=body))[0].total_cents == 837


def test_there_is_no_automatic_retry(tmp_path):
    fake = Fake(status(503))
    extractor = LiveExtractor(KEY, "m", 60, transport=httpx.MockTransport(fake))
    with pytest.raises(ExtractionError):
        extractor.extract(png(tmp_path), CATEGORIES)
    assert len(fake.requests) == 1


# --- one call at a time -----------------------------------------------------------------------------


def test_calls_are_serialized_by_a_lock(tmp_path):
    state = {"now": 0, "max": 0}
    guard = threading.Lock()

    def slow(request):
        with guard:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with guard:
            state["now"] -= 1
        return ok(answer())

    path = png(tmp_path)
    extractors = [LiveExtractor(KEY, "m", 60, transport=httpx.MockTransport(slow)) for _ in range(4)]  # separate instances
    threads = [threading.Thread(target=e.extract, args=(path, CATEGORIES)) for e in extractors]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert state["max"] == 1
