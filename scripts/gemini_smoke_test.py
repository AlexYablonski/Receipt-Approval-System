"""Gemini smoke test for module 9 (a throwaway helper; safe to delete afterwards).

It checks, in order, that:
  1. your GEMINI_API_KEY works (lists the Flash models you may call),
  2. one image + JSON-schema request works on the model we would use,
  3. optionally (--burst N) what a rate-limit answer (HTTP 429) looks like.

The key is read from the GEMINI_API_KEY environment variable and is never printed.
It sends a synthetic receipt drawn here, so no personal data leaves your machine.

Run from the repo root with the venv active:
    python scripts\\gemini_smoke_test.py
"""

import argparse
import base64
import io
import json
import os
import sys
import time
from decimal import Decimal, InvalidOperation

import httpx
from PIL import Image, ImageDraw, ImageFont

# GEMINI_BASE_URL exists only so this script can be tested against a fake server.
BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
CATEGORIES = ["Meals", "Travel", "Lodging", "Office supplies", "Other"]

PROMPT = (
    "Read this receipt image and return the data as JSON. "
    "Amounts must be decimal text such as 12.34 with no currency symbol. "
    "purchase_date must be YYYY-MM-DD. currency must be a 3-letter ISO 4217 code. "
    "For each line item pick exactly one category from the allowed list."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string"},
        "purchase_date": {"type": "string"},
        "currency": {"type": "string"},
        "total": {"type": "string"},
        "tax": {"type": "string"},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "amount": {"type": "string"},
                    "category": {"type": "string", "enum": CATEGORIES},
                },
                "required": ["amount", "category"],
            },
        },
    },
    "required": ["merchant", "purchase_date", "currency", "total", "tax", "line_items"],
}

# Words that mark models we do not want for reading receipts.
SKIP_WORDS = ("image", "tts", "live", "audio", "embedding", "computer", "robotics", "native")


def font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow: fixed-size bitmap font
        return ImageFont.load_default()


def make_receipt_png() -> bytes:
    """A fake receipt: Sample Cafe, 2026-03-14, two items 4.50 + 3.25, tax 0.62, total 8.37 USD."""
    image = Image.new("RGB", (640, 820), "white")
    draw = ImageDraw.Draw(image)
    big, small = font(38), font(26)
    right = 600

    def centered(text, f, y):
        draw.text(((640 - draw.textlength(text, font=f)) / 2, y), text, fill="black", font=f)

    def row(label, amount, f, y):
        draw.text((40, y), label, fill="black", font=f)
        draw.text((right - draw.textlength(amount, font=f), y), amount, fill="black", font=f)

    centered("SAMPLE CAFE", big, 40)
    centered("12 Example Street, Testville", small, 100)
    centered("Date: 2026-03-14   10:42", small, 140)
    draw.line((40, 190, right, 190), fill="black", width=2)
    row("Latte", "4.50", small, 220)
    row("Blueberry bagel", "3.25", small, 265)
    draw.line((40, 320, right, 320), fill="black", width=2)
    row("Subtotal", "7.75", small, 345)
    row("Tax 8%", "0.62", small, 390)
    row("TOTAL (USD)", "8.37", big, 450)
    centered("Paid by card - thank you!", small, 560)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def cents(text):
    """'8.37' or '$8.37' -> 837, or None if unreadable. Decimal, not float."""
    cleaned = "".join(ch for ch in str(text) if ch.isdigit() or ch == ".")
    try:
        return int(Decimal(cleaned) * 100)
    except (InvalidOperation, ValueError):
        return None


def interesting_headers(response):
    wanted = {k: v for k, v in response.headers.items() if k.lower().startswith("x-ratelimit") or k.lower() == "retry-after"}
    return wanted or "(none)"


def short_body(response, limit=700):
    text = response.text
    return text if len(text) <= limit else text[:limit] + " ...[cut]"


def list_models(client):
    names, token, response = [], None, None
    for _ in range(10):  # safety stop on paging
        params = {"pageSize": 200}
        if token:
            params["pageToken"] = token
        response = client.get(f"{BASE_URL}/v1beta/models", params=params)
        if response.status_code != 200:
            return response, []
        data = response.json()
        for model in data.get("models", []):
            if "generateContent" in model.get("supportedGenerationMethods", []):
                names.append(model["name"].removeprefix("models/"))
        token = data.get("nextPageToken")
        if not token:
            break
    return response, sorted(names)


def pick_model(names):
    usable = [n for n in names if not any(w in n for w in SKIP_WORDS)]
    for wanted in (
        [n for n in usable if "flash-lite" in n and "preview" not in n],
        [n for n in usable if "flash" in n and "preview" not in n],
        [n for n in usable if "flash-lite" in n],
        [n for n in usable if "flash" in n],
    ):
        if wanted:
            return wanted[-1]  # names sort oldest to newest, so the last is usually the newest
    return None


def build_body(image_b64, schema_key):
    return {
        "contents": [{"parts": [{"text": PROMPT}, {"inline_data": {"mime_type": "image/png", "data": image_b64}}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json", schema_key: SCHEMA},
    }


def answer_text(data):
    candidates = data.get("candidates") or []
    if not candidates:
        return None, f"no candidates (promptFeedback={data.get('promptFeedback')})"
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return text, candidates[0].get("finishReason")


def check(label, ok, detail):
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}: {detail}")
    return ok


def step_models(client):
    print("Step 1: list the models this key can call")
    response, names = list_models(client)
    print(f"  HTTP {response.status_code}")
    if response.status_code != 200:
        print(f"  Body: {short_body(response)}")
        return None, []
    flash = [n for n in names if "flash" in n and not any(w in n for w in SKIP_WORDS)]
    print(f"  {len(names)} models support generateContent. Flash-type ones:")
    for name in flash:
        print(f"    {name}")
    return response, names


def step_extract(client, model, save_image):
    print(f"\nStep 2: one image + JSON-schema request on '{model}'")
    png = make_receipt_png()
    if save_image:
        with open(save_image, "wb") as handle:
            handle.write(png)
        print(f"  Saved the test receipt to {save_image}")
    image_b64 = base64.b64encode(png).decode("ascii")

    response = elapsed = None
    for schema_key in ("responseJsonSchema", "responseSchema"):
        started = time.monotonic()
        response = client.post(f"{BASE_URL}/v1beta/models/{model}:generateContent", json=build_body(image_b64, schema_key))
        elapsed = time.monotonic() - started
        print(f"  Schema field '{schema_key}': HTTP {response.status_code} in {elapsed:.1f}s")
        if response.status_code == 400:
            print(f"  Body: {short_body(response)}")
            continue  # try the older field name
        break
    print(f"  Rate-limit headers: {interesting_headers(response)}")
    if response.status_code != 200:
        print(f"  Body: {short_body(response)}")
        return False

    data = response.json()
    print(f"  Token usage: {data.get('usageMetadata')}")
    text, finish = answer_text(data)
    print(f"  Finish reason: {finish}")
    try:
        parsed = json.loads(text or "")
    except json.JSONDecodeError:
        print(f"  Could not parse the answer as JSON. Raw text: {(text or '')[:500]!r}")
        return False
    print("  Parsed answer:")
    print("    " + json.dumps(parsed, indent=2).replace("\n", "\n    "))

    print("  Checks against what is drawn on the receipt:")
    items = parsed.get("line_items") or []
    results = [
        check("merchant", "sample cafe" in str(parsed.get("merchant", "")).lower(), parsed.get("merchant")),
        check("purchase_date", str(parsed.get("purchase_date", "")).strip() == "2026-03-14", parsed.get("purchase_date")),
        check("currency", str(parsed.get("currency", "")).strip().upper() == "USD", parsed.get("currency")),
        check("total (837 cents)", cents(parsed.get("total")) == 837, parsed.get("total")),
        check("tax (62 cents)", cents(parsed.get("tax")) == 62, parsed.get("tax")),
        check("two line items 450 + 325", sorted(cents(i.get("amount")) or -1 for i in items) == [325, 450], [i.get("amount") for i in items]),
        check("categories in the allowed list", all(i.get("category") in CATEGORIES for i in items), [i.get("category") for i in items]),
    ]
    return all(results)


def step_burst(client, model, count):
    print(f"\nStep 3: {count} quick text-only requests to see what a rate limit looks like")
    print("  (this spends free-tier quota; a 429 here is expected and is the point of the test)")
    body = {
        "contents": [{"parts": [{"text": "Reply with the single word OK."}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 16},
    }
    first_error = None
    for number in range(1, count + 1):
        started = time.monotonic()
        response = client.post(f"{BASE_URL}/v1beta/models/{model}:generateContent", json=body)
        print(f"  request {number}: HTTP {response.status_code} in {time.monotonic() - started:.1f}s")
        if response.status_code != 200 and first_error is None:
            first_error = response
    if first_error is None:
        print("  No error in this burst (the limit is higher than the burst size).")
    else:
        print(f"  First non-200 answer: HTTP {first_error.status_code}")
        print(f"  Rate-limit headers: {interesting_headers(first_error)}")
        print(f"  Body: {short_body(first_error)}")


def main():
    parser = argparse.ArgumentParser(description="Gemini smoke test for the receipt app")
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", ""), help="model id; default: newest non-preview Flash-Lite found")
    parser.add_argument("--burst", type=int, default=0, help="also send N quick requests to see a 429 (max 20)")
    parser.add_argument("--save-image", default="", help="write the synthetic test receipt to this PNG path")
    args = parser.parse_args()

    key = os.environ.get("GEMINI_API_KEY", "").strip().strip("\"'")  # cmd's `set X="..."` keeps the quotes
    if not key:
        print("GEMINI_API_KEY is not set in this Command Prompt window. See the setup steps.")
        return 2

    timeout = httpx.Timeout(60.0, connect=5.0)  # short connect limit, long read limit (our design decision)
    try:
        with httpx.Client(headers={"x-goog-api-key": key}, timeout=timeout) as client:
            response, names = step_models(client)
            if response is None:
                print("\nThe key was not accepted or the service is unreachable. Stop here and send me the output above.")
                return 1
            model = args.model or pick_model(names)
            if not model:
                print("\nNo Flash-type model found. Re-run with --model <id> using one from the list above.")
                return 1
            ok = step_extract(client, model, args.save_image)
            if args.burst > 0:
                step_burst(client, model, min(args.burst, 20))
    except httpx.TimeoutException as error:
        print(f"\nTimed out ({type(error).__name__}). Check your internet connection and try again.")
        return 1
    except httpx.HTTPError as error:
        print(f"\nNetwork error ({type(error).__name__}): {error}")
        return 1

    print("\nRESULT:", "all checks passed" if ok else "something failed; send me the full output above")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
