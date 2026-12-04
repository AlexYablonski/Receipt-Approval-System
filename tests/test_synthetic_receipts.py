"""The committed synthetic receipts (scripts/make_synthetic_receipts.py): the images and ground_truth.json agree,
and a pretend model that reads each receipt perfectly gives exactly the ground truth through the live extractor.
No network. The test against the real Gemini service is in test_live_real.py."""

import hashlib
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageOps

from app.services.extractors import live
from app.services.extractors.live import LiveExtractor

RECEIPTS = Path(__file__).parent / "receipts"
TRUTH = json.loads((RECEIPTS / "ground_truth.json").read_text(encoding="utf-8"))
CATEGORIES = ["Meals", "Travel", "Lodging", "Office supplies", "Other"]
READABLE = {name: data for name, data in TRUTH.items() if not data.get("expect_failure")}


def test_every_image_has_ground_truth_and_the_other_way_round():
    images = {p.name for p in RECEIPTS.iterdir() if p.suffix in (".png", ".jpg")}
    assert images == set(TRUTH)


def test_there_are_the_kinds_of_receipt_the_plan_asked_for():
    expected = {
        "blurry.png", "retail_tax.png", "corporate_invoice_vat.png", "restaurant_tip.png", "hotel_multinight.png", "fuel.png",
        "taxi_gbp.png", "total_only.png", "french_eur_comma.png", "gbp_vat_included.png", "faded_thermal.png",
        "phone_photo_rotated.jpg", "long_thermal.png", "discount_line.png", "german_ambiguous_date.png",
        "near_duplicate_of_retail_tax.jpg", "not_a_receipt.png", "future_date.png",
    }
    assert set(TRUTH) == expected


@pytest.mark.parametrize("name", sorted(TRUTH))
def test_every_image_opens(name):
    with Image.open(RECEIPTS / name) as image:
        image.load()
        assert image.width > 100 and image.height > 100


@pytest.mark.parametrize("name, data", sorted(READABLE.items()))
def test_the_ground_truth_adds_up_unless_the_receipt_is_a_known_mismatch(name, data):
    adds_up = sum(data["line_items_cents"]) + (data["tax_cents"] or 0) == data["total_cents"]
    assert adds_up == (not data.get("totals_mismatch")), name


def test_the_phone_photo_is_stored_sideways_with_an_exif_tag_and_is_upright_after_the_extractor_prep():
    stored = Image.open(RECEIPTS / "phone_photo_rotated.jpg")
    assert stored.getexif()[0x0112] == 6
    upright = ImageOps.exif_transpose(stored)
    assert upright.size == stored.size[::-1]  # a quarter turn swaps width and height
    assert upright.width > upright.height  # the drawn receipt is wider than tall, so upright means landscape
    sent, _ = live._prepare_image(RECEIPTS / "phone_photo_rotated.jpg")
    assert Image.open(__import__("io").BytesIO(sent)).size == upright.size


def test_the_long_roll_is_long():
    with Image.open(RECEIPTS / "long_thermal.png") as image:
        assert image.height > 1500 and image.height / image.width > 2.5


def test_the_near_duplicate_has_different_bytes_but_the_same_ground_truth():
    original = (RECEIPTS / "retail_tax.png").read_bytes()
    copy = (RECEIPTS / "near_duplicate_of_retail_tax.jpg").read_bytes()
    assert hashlib.sha256(original).digest() != hashlib.sha256(copy).digest()  # so file_hash alone cannot catch it
    a, b = dict(TRUTH["retail_tax.png"]), dict(TRUTH["near_duplicate_of_retail_tax.jpg"])
    a.pop("notes", None), b.pop("notes", None)
    assert a == b


def perfect_reading(data):
    """What a model that reads the receipt perfectly would answer, as decimal text."""
    def text(cents):
        return "" if cents is None else f"{cents // 100}.{cents % 100:02d}"

    printed = "03.04.2026" if data.get("ambiguous_date") else data["purchase_date"]
    return {
        "merchant": data["merchant"],
        "purchase_date": data["purchase_date"],
        "date_as_printed": printed,
        "currency": data["currency"],
        "total": text(data["total_cents"]),
        "tax": text(data["tax_cents"]),
        "line_items": [{"amount": text(c), "category": "Other"} for c in data["line_items_cents"]],
    }


@pytest.mark.parametrize("name, data", sorted(READABLE.items()))
def test_a_perfect_reading_of_each_receipt_gives_the_ground_truth(name, data):
    answer = perfect_reading(data)
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}, "finishReason": "STOP"}]}
    extractor = LiveExtractor("k", "m", 60, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    result = extractor.extract(RECEIPTS / name, CATEGORIES)

    assert result.merchant == data["merchant"]
    assert result.purchase_date == date.fromisoformat(data["purchase_date"])
    assert result.currency == data["currency"]
    assert result.total_cents == data["total_cents"]
    assert result.tax_cents == data["tax_cents"]
    assert [item.amount_cents for item in result.line_items] == data["line_items_cents"]
    # The confidence rules react to exactly the receipts built to trigger them.
    assert (result.confidence["total"] == live.SCORE_WEAK) == bool(data.get("totals_mismatch"))
    assert (result.confidence["purchase_date"] == live.SCORE_WEAK) == bool(data.get("ambiguous_date"))
    assert (result.confidence["purchase_date"] == live.SCORE_SUSPECT) == bool(data.get("future_date"))


def test_a_model_that_finds_nothing_in_the_not_a_receipt_image_ends_in_a_failure():
    nothing = {"merchant": "", "purchase_date": "", "date_as_printed": "", "currency": "", "total": "", "tax": "", "line_items": []}
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(nothing)}]}, "finishReason": "STOP"}]}
    extractor = LiveExtractor("k", "m", 60, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    with pytest.raises(live.ExtractionError) as caught:
        extractor.extract(RECEIPTS / "not_a_receipt.png", CATEGORIES)

    assert caught.value.code == "unusable"
