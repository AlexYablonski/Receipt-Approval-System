"""Draws the synthetic test receipts and their ground truth (module 9, M9-9).

Every merchant, address and number here is invented. Nothing is copied from a real receipt, so these images
are safe to commit and safe to send to the Gemini free tier (which may use what it receives).

Run from the repo root (the folder with docker-compose.yml), with the venv active:
    python scripts\\make_synthetic_receipts.py

It writes tests/receipts/*.png|jpg and tests/receipts/ground_truth.json. The images are committed, so you only
rerun this to change a receipt. The ground truth is built from the same numbers that are drawn, so the two
cannot disagree. Needs a TrueType font with accents and the euro and pound signs; it looks for DejaVu Sans Mono,
Consolas and Courier New and stops with a message if it finds none.
"""

import json
import random
import sys
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "tests" / "receipts"
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/cour.ttf",
    "/System/Library/Fonts/Menlo.ttc",
]


def font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    sys.exit("No suitable TrueType font found. Add a path with accents and the euro sign to FONT_CANDIDATES.")


def money(cents: int, decimal: str = ".", before: str = "", after: str = "") -> str:
    whole, fraction = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{before}{whole}{decimal}{fraction:02d}{after}"


# --- drawing --------------------------------------------------------------------------------------
# A receipt is a list of lines: ("c", text, size) centered, ("r", left, right, size) a label and an amount,
# ("rule",) a dashed line, ("gap", pixels).


def draw_lines(lines, width=640, margin=36, ink=(0, 0, 0), paper=(255, 255, 255), min_height=0) -> Image.Image:
    heights = []
    for line in lines:
        kind = line[0]
        heights.append(line[1] if kind == "gap" else (14 if kind == "rule" else int(line[-1] * 1.45)))
    image = Image.new("RGB", (width, max(sum(heights) + 2 * margin, min_height)), paper)
    pen = ImageDraw.Draw(image)
    y = margin
    for line, height in zip(lines, heights):
        kind = line[0]
        if kind == "c":
            f = font(line[2])
            pen.text(((width - pen.textlength(line[1], font=f)) / 2, y), line[1], font=f, fill=ink)
        elif kind == "r":
            f = font(line[3])
            pen.text((margin, y), line[1], font=f, fill=ink)
            pen.text((width - margin - pen.textlength(line[2], font=f), y), line[2], font=f, fill=ink)
        elif kind == "rule":
            for x in range(margin, width - margin, 14):
                pen.line((x, y + 6, x + 7, y + 6), fill=ink, width=2)
        y += height
    return image


def fade(image: Image.Image, seed: int) -> Image.Image:
    """Old thermal paper: pale grey ink on off-white paper, with speckle."""
    rng = random.Random(seed)
    pale = Image.blend(image.convert("L").convert("RGB"), Image.new("RGB", image.size, (232, 228, 216)), 0.78)
    pixels = pale.load()
    for _ in range(image.width * image.height // 40):
        x, y = rng.randrange(image.width), rng.randrange(image.height)
        shade = rng.randrange(-22, 22)
        r, g, b = pixels[x, y]
        pixels[x, y] = (max(0, r + shade), max(0, g + shade), max(0, b + shade))
    return pale


def table_lines(rows):
    return [("r", label, amount, 24) for label, amount in rows]


# --- the receipts -----------------------------------------------------------------------------------
# Each builder returns (image, truth). truth fields: merchant, purchase_date, currency, total_cents, tax_cents,
# line_items_cents, plus how strictly a live run is judged ("must": fields that have to match) and notes.

ALL = ["merchant", "purchase_date", "currency", "total_cents", "tax_cents", "line_items_cents"]


def truth(merchant, day, currency, total, tax, items, must, **extra):
    data = {
        "merchant": merchant,
        "purchase_date": day.isoformat(),
        "currency": currency,
        "total_cents": total,
        "tax_cents": tax,
        "line_items_cents": items,
        "must": must,
    }
    data.update(extra)
    return data


def retail_tax():
    items = [("Work gloves", 1299), ("Duct tape", 649), ("AA batteries 8pk", 999)]
    subtotal = sum(cents for _, cents in items)
    tax = round(subtotal * 8 / 100)
    lines = [
        ("c", "MAPLE STREET HARDWARE", 32), ("c", "48 Example Road, Testville", 22), ("c", "Tel 555-0142", 22),
        ("c", "2026-02-11   14:07   Reg 3", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Sales tax 8%", money(tax), 24), ("gap", 8),
        ("r", "TOTAL USD", money(subtotal + tax), 30), ("gap", 16), ("c", "Thank you for shopping!", 22),
    ]
    return draw_lines(lines), truth("Maple Street Hardware", date(2026, 2, 11), "USD", subtotal + tax, tax, [c for _, c in items], ALL)


def corporate_invoice():
    net = 95000 + 12000
    vat = round(net * 19 / 100)
    lines = [
        ("c", "NORTHWIND CONSULTING GMBH", 40), ("c", "Beispielweg 12, 10115 Teststadt", 24),
        ("c", "VAT ID DE000000000", 24), ("gap", 24), ("c", "INVOICE 2026-0417", 34),
        ("r", "Invoice date:", "2026-05-20", 26), ("r", "Customer:", "Example Corp Ltd", 26), ("gap", 20), ("rule",),
        ("r", "Description", "Amount EUR", 26), ("rule",),
        ("r", "Consulting, 10 h x 95.00", money(95000), 26), ("r", "Travel expenses", money(12000), 26), ("rule",),
        ("r", "Net total", money(net), 26), ("r", "VAT 19%", money(vat), 26), ("gap", 10),
        ("r", "TOTAL DUE (EUR)", money(net + vat), 32), ("gap", 24), ("c", "Payable within 30 days", 24),
    ]
    image = draw_lines(lines, width=1240, margin=90, min_height=1754)  # A4 at 150 dpi
    return image, truth("Northwind Consulting GmbH", date(2026, 5, 20), "EUR", net + vat, vat, [95000, 12000], ALL)


def restaurant_tip():
    items = [("Burger", 1450), ("Garden salad", 975), ("Soda", 300)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 8 / 100)
    tip = 500
    lines = [
        ("c", "HARBOR GRILL", 36), ("c", "7 Example Pier", 22), ("c", "2026-06-02  19:31  Table 12", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 8%", money(tax), 24), ("r", "Tip", money(tip), 24), ("gap", 8),
        ("r", "TOTAL USD", money(subtotal + tax + tip), 30),
    ]
    return draw_lines(lines), truth(
        "Harbor Grill", date(2026, 6, 2), "USD", subtotal + tax + tip, tax, [c for _, c in items],
        ["merchant", "purchase_date", "currency", "total_cents", "tax_cents"],
        notes="the tip makes items + tax smaller than the total on purpose (a totals mismatch)", totals_mismatch=True,
    )


def hotel():
    items = [("Room, 3 nights x 129.00", 38700), ("Breakfast, 2 x 12.00", 2400), ("Parking, 3 x 15.00", 4500)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 12 / 100)
    lines = [
        ("c", "LAKESIDE INN", 36), ("c", "1 Example Shore Drive", 22), ("c", "Guest folio  Room 214", 22),
        ("c", "Check-in 2026-07-08   Check-out 2026-07-11", 20), ("rule",),
        *[("r", n, money(c), 22) for n, c in items], ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Occupancy tax 12%", money(tax), 24), ("gap", 8),
        ("r", "TOTAL USD", money(subtotal + tax), 30), ("c", "Settled to card", 22),
    ]
    return draw_lines(lines), truth(
        "Lakeside Inn", date(2026, 7, 11), "USD", subtotal + tax, tax, [c for _, c in items],
        ["merchant", "currency", "total_cents", "tax_cents"],
        notes="the stay spans several dates (the check-out date is the purchase date used here)",
    )


def fuel():
    lines = [
        ("c", "ROADWAY FUEL STOP", 34), ("c", "Highway 9, Exit 14", 22), ("c", "2026-08-19  07:52  Pump 6", 22), ("rule",),
        ("r", "Unleaded 11.482 gal", "", 24), ("r", "@ 3.499 / gal", money(4018), 24), ("rule",),
        ("r", "TOTAL USD", money(4018), 30), ("c", "VISA ****0000", 22),
    ]
    return draw_lines(lines), truth("Roadway Fuel Stop", date(2026, 8, 19), "USD", 4018, None, [4018], ALL)


def taxi():
    lines = [
        ("c", "CITY CAB CO.", 36), ("c", "Trip 88-1204", 22), ("c", "21/09/2026   23:15", 22), ("rule",),
        ("r", "Fare", money(1860, before="GBP "), 24), ("r", "Booking fee", money(150, before="GBP "), 24), ("rule",),
        ("r", "TOTAL", money(2010, before="GBP "), 30),
    ]
    return draw_lines(lines), truth("City Cab Co.", date(2026, 9, 21), "GBP", 2010, None, [1860, 150], ALL)


def total_only():
    lines = [("c", "CORNER NEWSSTAND", 34), ("c", "2026-10-03", 24), ("gap", 20), ("r", "TOTAL", money(675, before="$"), 32), ("c", "Thank you", 22)]
    return draw_lines(lines), truth(
        "Corner Newsstand", date(2026, 10, 3), "USD", 675, None, [675],
        ["merchant", "purchase_date", "currency", "total_cents", "line_items_cents"],
        notes="no line items printed: the extractor builds one item equal to the total",
    )


def french_euro_comma():
    items = [("Baguette", 120), ("Croissant 2 x 1,10", 220), ("Tarte aux pommes", 850)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 5.5 / 100)
    lines = [
        ("c", "BOULANGERIE DU MARCHÉ", 32), ("c", "3 rue de l'Exemple, Testville", 22), ("c", "14/03/2026   08:21", 22), ("rule",),
        *table_lines([(n, money(c, ",", after=" €")) for n, c in items]), ("rule",),
        ("r", "Sous-total", money(subtotal, ",", after=" €"), 24), ("r", "TVA 5,5%", money(tax, ",", after=" €"), 24), ("gap", 8),
        ("r", "TOTAL", money(subtotal + tax, ",", after=" €"), 30), ("c", "Merci de votre visite", 22),
    ]
    return draw_lines(lines), truth("Boulangerie du Marché", date(2026, 3, 14), "EUR", subtotal + tax, tax, [c for _, c in items], ALL)


def gbp_vat_included():
    items = [("Paperback novel", 899), ("Notebook", 450), ("Pen set", 325)]
    total = sum(c for _, c in items)
    vat = 279
    lines = [
        ("c", "THE CORNER BOOKSHOP", 32), ("c", "9 Example Lane, Testtown", 22), ("c", "05/11/2026  16:40", 22), ("rule",),
        *table_lines([(n, money(c, before="£")) for n, c in items]), ("rule",),
        ("r", "TOTAL", money(total, before="£"), 30), ("r", "includes VAT 20%", money(vat, before="£"), 22),
    ]
    return draw_lines(lines), truth(
        "The Corner Bookshop", date(2026, 11, 5), "GBP", total, vat, [c for _, c in items],
        ["merchant", "currency", "total_cents"],
        notes="VAT is already inside the total, so items + tax is larger than the total (a totals mismatch)", totals_mismatch=True,
    )


def faded_thermal():
    items = [("Vitamin C 500mg", 429), ("Cough drops", 799)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 6 / 100)
    lines = [
        ("c", "PINE VALLEY PHARMACY", 32), ("c", "2026-04-27   11:12", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 6%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 28),
    ]
    return fade(draw_lines(lines), seed=7), truth(
        "Pine Valley Pharmacy", date(2026, 4, 27), "USD", subtotal + tax, tax, [c for _, c in items],
        ["total_cents", "currency"], notes="pale ink and speckle, like old thermal paper",
    )


def blurry():
    items = [("Latte", 475), ("Blueberry muffin", 350)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 8 / 100)
    lines = [
        ("c", "DAILY GRIND COFFEE", 34), ("c", "2026-01-23   08:05", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 8%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 30),
    ]
    return draw_lines(lines).filter(ImageFilter.GaussianBlur(1.7)), truth(
        "Daily Grind Coffee", date(2026, 1, 23), "USD", subtotal + tax, tax, [c for _, c in items],
        ["total_cents"], notes="out-of-focus photo",
    )


def long_thermal():
    rng = random.Random(11)
    names = ["Bananas", "Whole milk", "Brown bread", "Eggs 12pk", "Cheddar", "Pasta", "Tomato sauce", "Apples", "Rice 2kg",
             "Olive oil", "Yogurt", "Spinach", "Chicken", "Orange juice", "Cereal", "Butter", "Onions", "Potatoes"]
    items = [(rng.choice(names), rng.randrange(99, 1099)) for _ in range(42)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 7 / 100)
    lines = [("c", "GREENWAY GROCERY", 34), ("c", "2026-09-05   17:48", 22), ("rule",),
             *[("r", n, money(c), 22) for n, c in items], ("rule",),
             ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 7%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 30)]
    return draw_lines(lines, width=560), truth(
        "Greenway Grocery", date(2026, 9, 5), "USD", subtotal + tax, tax, [c for _, c in items],
        ["merchant", "currency", "total_cents"], notes="a very long roll: 42 items, about 1,600 pixels tall",
    )


def discount_line():
    subtotal = 8900 + 2400 - 1000
    tax = round(subtotal * 8 / 100)
    lines = [
        ("c", "WESTSIDE OUTFITTERS", 32), ("c", "2026-11-27   13:30", 22), ("rule",),
        ("r", "Rain jacket", money(8900), 24), ("r", "Scarf", money(2400), 24), ("r", "Member discount", money(-1000), 24), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 8%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 30),
    ]
    return draw_lines(lines), truth(
        "Westside Outfitters", date(2026, 11, 27), "USD", subtotal + tax, tax, [8900, 2400],
        ["merchant", "currency", "total_cents"],
        notes="a negative discount line, which the app does not model (items + tax will not match the total)", totals_mismatch=True,
    )


def german_ambiguous_date():
    items = [("Brötchen 6 x 0,45", 270), ("Butterbrezel", 180), ("Filterkaffee", 290)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 7 / 100)
    lines = [
        ("c", "BÄCKEREI SONNENSCHEIN", 32), ("c", "Musterstraße 5, Teststadt", 22), ("c", "Datum: 03.04.2026   07:44", 22), ("rule",),
        *table_lines([(n, money(c, ",", after=" €")) for n, c in items]), ("rule",),
        ("r", "Zwischensumme", money(subtotal, ",", after=" €"), 24), ("r", "MwSt 7%", money(tax, ",", after=" €"), 24), ("gap", 8),
        ("r", "Gesamtbetrag", money(subtotal + tax, ",", after=" €"), 30), ("c", "Vielen Dank!", 22),
    ]
    return draw_lines(lines), truth(
        "Bäckerei Sonnenschein", date(2026, 4, 3), "EUR", subtotal + tax, tax, [c for _, c in items],
        ["currency", "total_cents", "purchase_date"], notes="03.04.2026 is 3 April in Germany; the date score should be lowered",
        ambiguous_date=True,
    )


def phone_photo():
    items = [("Pasta primavera", 1800), ("Sparkling water", 650)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 8 / 100)
    lines = [
        ("c", "RIVERSIDE BISTRO", 34), ("c", "2026-10-17   20:12", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 8%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 30),
    ]
    return draw_lines(lines), truth(
        "Riverside Bistro", date(2026, 10, 17), "USD", subtotal + tax, tax, [c for _, c in items], ALL,
        notes="saved sideways with an EXIF orientation tag, like a phone photo",
    )


def future_date():
    items = [("Exhibit booth deposit", 15000), ("Printed banner", 4200)]
    subtotal = sum(c for _, c in items)
    tax = round(subtotal * 8 / 100)
    lines = [
        ("c", "SUMMIT EXPO CENTER", 34), ("c", "200 Example Plaza, Testville", 22), ("c", "2035-03-15   10:30", 22), ("rule",),
        *table_lines([(n, money(c)) for n, c in items]), ("rule",),
        ("r", "Subtotal", money(subtotal), 24), ("r", "Tax 8%", money(tax), 24), ("r", "TOTAL USD", money(subtotal + tax), 30),
    ]
    return draw_lines(lines), truth(
        "Summit Expo Center", date(2035, 3, 15), "USD", subtotal + tax, tax, [c for _, c in items],
        ["purchase_date", "total_cents", "currency"],
        notes="dated far in the future on purpose: the date score drops to the lowest level (an orange eye)",
        future_date=True,
    )


def not_a_receipt():
    image = Image.new("RGB", (640, 480), (150, 200, 240))
    pen = ImageDraw.Draw(image)
    pen.rectangle((0, 320, 640, 480), fill=(90, 160, 80))
    pen.polygon([(60, 320), (220, 130), (380, 320)], fill=(110, 110, 120))
    pen.polygon([(260, 320), (420, 90), (600, 320)], fill=(130, 130, 140))
    pen.ellipse((500, 30, 570, 100), fill=(255, 220, 90))
    return image, {"expect_failure": True, "must": [], "notes": "a mountain drawing, not a receipt"}


def save(name, image, data, out, **save_args):
    image.save(OUT / name, **save_args)
    out[name] = data


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, builder in [
        ("retail_tax.png", retail_tax), ("corporate_invoice_vat.png", corporate_invoice), ("restaurant_tip.png", restaurant_tip),
        ("hotel_multinight.png", hotel), ("fuel.png", fuel), ("taxi_gbp.png", taxi), ("total_only.png", total_only),
        ("french_eur_comma.png", french_euro_comma), ("gbp_vat_included.png", gbp_vat_included),
        ("faded_thermal.png", faded_thermal), ("blurry.png", blurry), ("long_thermal.png", long_thermal),
        ("discount_line.png", discount_line), ("german_ambiguous_date.png", german_ambiguous_date), ("future_date.png", future_date), ("not_a_receipt.png", not_a_receipt),
    ]:
        image, data = builder()
        save(name, image, data, out)

    # A phone photo: stored rotated a quarter turn, with EXIF orientation 6 ("rotate 90 degrees clockwise to view").
    upright, data = phone_photo()
    exif = Image.Exif()
    exif[0x0112] = 6
    save("phone_photo_rotated.jpg", upright.rotate(90, expand=True), data, out, quality=90, exif=exif)

    # The near-duplicate of retail_tax: same receipt, re-saved as a lossy JPEG and cropped a few pixels (for module 10).
    original, data = retail_tax()
    cropped = original.crop((3, 4, original.width - 2, original.height - 3))
    save("near_duplicate_of_retail_tax.jpg", cropped, dict(data, notes="the same receipt as retail_tax.png, re-saved and cropped"), out, quality=62)

    # Self-check: unless a receipt is marked as a known mismatch, items + tax must equal the total.
    for name, data in out.items():
        if data.get("expect_failure") or data.get("totals_mismatch"):
            continue
        assert sum(data["line_items_cents"]) + (data["tax_cents"] or 0) == data["total_cents"], name

    (OUT / "ground_truth.json").write_text(json.dumps(dict(sorted(out.items())), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(out)} receipts and ground_truth.json to {OUT}")


if __name__ == "__main__":
    main()
