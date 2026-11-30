#!/usr/bin/env python3
"""
Deterministic Argos price/stock checker. No LLM in the loop.

Usage:
    python3 argos_check.py --url https://www.argos.co.uk/product/9484579 \
                            --postcode "YOUR_POSTCODE" \
                            --csv /opt/data/home/argos_price_history.csv

Exit codes:
    0 = success, row appended
    1 = navigation / extraction failure (nothing written to CSV)
    2 = partial extraction (row written, but some fields missing — check logs)

Design notes:
    - Every extraction step degrades gracefully to None rather than raising,
      EXCEPT product name and list price, which are required — if those two
      can't be found the script exits 1 and writes nothing, because a CSV
      row without them is useless and would corrupt the "lowest price"
      query later.
    - Cookie-consent banner presence is genuinely nondeterministic on Argos
      (confirmed via live testing: appeared once, absent on a later run).
      This is handled as a soft, timeboxed attempt — never a hard failure.
    - Promo/discount extraction is regex-based against confirmed live text:
      "Save 10% on selected home brands... Use code HOME10 at checkout."
      If Argos changes this wording, discount fields fall back to None and
      effective_price falls back to list_price (i.e. no promo applied) —
      this is a safe default, not a silent wrong number.
    - Browser fingerprint OS is "linux" to match the container's real OS.
      A spoofed Windows fingerprint (os="windows") was blocked by Akamai in
      paired tests against the same URLs and IP where the Linux fingerprint
      loaded normally.
    - Akamai may serve a tiny JS interstitial (empty <title>) that resolves
      into the real page within seconds; wait_for_title() waits for it before
      the block-title check. "Access Denied" has a non-empty title, so real
      blocks are not delayed.
"""

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime, timezone

from camoufox.sync_api import Camoufox

PROXY_SERVER = "socks5://xray-client:1080"

CSV_FIELDS = [
    "timestamp_utc",
    "product_code",
    "product_url",
    "product_name",
    "list_price",
    "discount_pct",
    "promo_code",
    "effective_price",
    "target_price",
    "price_alert",
    "collection_available",
    "collection_text",
    "delivery_available",
    "delivery_text",
    "stock_rate_limited",
    "postcode",
]

COOKIE_BUTTON_LABELS = [
    "Refuse", "Reject", "Required only", "Essential only", "Decline",
    "Accept all", "Necessary only",
]

# OneTrust is the confirmed consent vendor on argos.co.uk (id="onetrust-consent-sdk").
# These IDs are OneTrust's own stable widget IDs, not guessed page text — far more
# reliable than label matching, and won't break if Argos changes the visible copy.
ONETRUST_REJECT_SELECTORS = [
    "#onetrust-reject-all-handler",
    "#onetrust-accept-btn-handler",  # fallback: accepting also clears the overlay
]

# Two independent searches instead of one combined regex — a single pattern with
# a lazy quantifier (.*?) followed by an optional group short-circuits as soon as
# the first (percentage) part matches, and never attempts the second (code) part.
# Splitting removes that ambiguity regardless of ordering/distance in the text.
PROMO_PCT_RE = re.compile(r"Save\s+(\d+(?:\.\d+)?)\s*%")
PROMO_CODE_RE = re.compile(r"[Uu]se code\s+([A-Z0-9]{3,15})\s+at checkout")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", file=sys.stderr)


def sanitize_for_filename(timestamp_iso: str) -> str:
    return timestamp_iso.replace(":", "-").replace("+00:00", "Z")


def save_screenshot(page, screenshot_dir: str, product_code: str, timestamp_iso: str, tag: str) -> None:
    """Best-effort screenshot capture. Never raises — a failed screenshot
    must not abort the actual price check."""
    try:
        os.makedirs(screenshot_dir, exist_ok=True)
        fname = f"{product_code}_{sanitize_for_filename(timestamp_iso)}_{tag}.png"
        path = os.path.join(screenshot_dir, fname)
        page.screenshot(path=path, full_page=True)
        log(f"Screenshot saved: {path}")
    except Exception as e:
        log(f"Screenshot capture failed (non-fatal): {e}")


def save_html_dump(page, screenshot_dir: str, product_code: str, timestamp_iso: str, tag: str) -> None:
    """Best-effort full-page HTML capture, saved alongside screenshots.
    Used for cases where a screenshot alone doesn't show enough DOM detail
    to diagnose why an expected element never appeared."""
    try:
        os.makedirs(screenshot_dir, exist_ok=True)
        fname = f"{product_code}_{sanitize_for_filename(timestamp_iso)}_{tag}.html"
        path = os.path.join(screenshot_dir, fname)
        with open(path, "w", encoding="utf-8") as f:
            f.write(page.content())
        log(f"HTML dump saved: {path}")
    except Exception as e:
        log(f"HTML dump failed (non-fatal): {e}")


def cleanup_old_screenshots(screenshot_dir: str, max_age_days: int = 30) -> None:
    """Delete screenshots older than max_age_days. Best-effort, non-fatal."""
    import time
    try:
        if not os.path.isdir(screenshot_dir):
            return
        cutoff = time.time() - (max_age_days * 86400)
        removed = 0
        for fname in os.listdir(screenshot_dir):
            fpath = os.path.join(screenshot_dir, fname)
            try:
                if os.path.isfile(fpath) and os.path.getmtime(fpath) < cutoff:
                    os.remove(fpath)
                    removed += 1
            except OSError:
                continue
        if removed:
            log(f"Cleaned up {removed} screenshot(s) older than {max_age_days} days")
    except Exception as e:
        log(f"Screenshot cleanup failed (non-fatal): {e}")


def extract_product_code(url: str) -> str:
    m = re.search(r"/product/(\d+)", url)
    return m.group(1) if m else "unknown"


def dismiss_cookie_banner(page) -> bool:
    """Best-effort cookie dismissal. Returns True if something was clicked.

    Tries OneTrust's own stable widget IDs first (confirmed vendor on argos.co.uk
    via id="onetrust-consent-sdk"), then falls back to generic label matching for
    resilience if Argos ever switches consent vendors.
    """
    try:
        page.wait_for_selector("#onetrust-consent-sdk", timeout=3000, state="visible")
        for sel in ONETRUST_REJECT_SELECTORS:
            loc = page.locator(sel)
            if loc.count() > 0:
                loc.first.click(timeout=3000)
                log(f"Dismissed OneTrust banner via {sel}")
                try:
                    page.wait_for_selector("#onetrust-consent-sdk", state="hidden", timeout=5000)
                except Exception:
                    log("OneTrust banner element still in DOM after click (may be fading/detaching)")
                page.wait_for_timeout(500)
                return True
        log("OneTrust banner detected but no known button matched")
    except Exception:
        log("No OneTrust banner detected within 3s — trying generic label fallback")

    for label in COOKIE_BUTTON_LABELS:
        try:
            loc = page.get_by_role("button", name=label)
            if loc.count() > 0:
                loc.first.click(timeout=2000)
                log(f"Dismissed cookie banner via '{label}'")
                page.wait_for_timeout(1000)
                return True
        except Exception:
            continue
    # Also check inside iframes (some consent vendors use OneTrust-style iframes)
    try:
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            for label in COOKIE_BUTTON_LABELS:
                try:
                    loc = frame.get_by_role("button", name=label)
                    if loc.count() > 0:
                        loc.first.click(timeout=2000)
                        log(f"Dismissed cookie banner (iframe) via '{label}'")
                        page.wait_for_timeout(1000)
                        return True
                except Exception:
                    continue
    except Exception:
        pass
    log("No cookie banner found (or already dismissed) — continuing")
    return False


def extract_product_name(page) -> str | None:
    try:
        texts = page.locator("h1").all_text_contents()
        if texts and texts[0].strip():
            return texts[0].strip()[:120]
    except Exception as e:
        log(f"product name extraction error: {e}")
    return None


def extract_list_price(page) -> float | None:
    try:
        h2_texts = page.locator("h2").all_text_contents()
        for t in h2_texts:
            m = re.search(r"£\s*([\d,]+\.\d{2})", t)
            if m:
                return float(m.group(1).replace(",", ""))
    except Exception as e:
        log(f"list price extraction error: {e}")
    return None


def extract_promo(page) -> tuple[float | None, str | None]:
    """Returns (discount_pct, promo_code). Both None if no promo found/parseable."""
    try:
        # Defensive re-check: OneTrust's banner has been observed loading
        # asynchronously — absent at initial page load, present a few seconds
        # later. Cheap no-op if nothing's there.
        dismiss_cookie_banner(page)

        for label in ["View special offer", "Special offers"]:
            loc = page.get_by_text(label, exact=False)
            if loc.count() > 0:
                try:
                    loc.first.click(timeout=3000)
                except Exception:
                    log("Promo click blocked (likely late cookie overlay) — retrying once")
                    dismiss_cookie_banner(page)
                    loc.first.click(timeout=3000)
                page.wait_for_timeout(1000)
                break
        else:
            return None, None  # no special-offer element on page at all

        body_text = page.locator("body").inner_text()
        pct_match = PROMO_PCT_RE.search(body_text)
        code_match = PROMO_CODE_RE.search(body_text)
        pct = float(pct_match.group(1)) if pct_match else None
        code = code_match.group(1) if code_match else None
        return pct, code
    except Exception as e:
        log(f"promo extraction error (non-fatal): {e}")
    return None, None


def check_stock(page, postcode: str, screenshot_dir: str | None = None,
                 product_code: str = "", timestamp: str = "") -> tuple[bool | None, str, bool | None, str, bool]:
    """Returns (collection_available, collection_text, delivery_available, delivery_text, rate_limited)."""
    collection_available = None
    collection_text = ""
    delivery_available = None
    delivery_text = ""
    rate_limited = False
    try:
        # Defensive re-check: the promo click above (or further lazy-loaded JS)
        # can cause the consent overlay to reappear or re-intercept clicks even
        # if it was dismissed earlier in the run. Cheap no-op if already gone.
        dismiss_cookie_banner(page)

        postcode_box = page.get_by_placeholder("Postcode or town")
        if postcode_box.count() == 0:
            log("Postcode input not found — skipping stock check")
            return None, "", None, "", False
        postcode_box.first.fill(postcode)
        page.wait_for_timeout(500)

        check_btn = page.get_by_role("button", name="Check")
        if check_btn.count() == 0:
            log("Check button not found — skipping stock check")
            return None, "", None, "", False
        check_btn.first.click(timeout=5000)

        # The stock-check result is populated by an AJAX call after clicking
        # Check. Confirmed via live HTML inspection: on failure, the response
        # can come back as an explicit "Too Many Requests" (HTTP 429) message
        # rendered into the page — a genuine, endpoint-specific rate limit,
        # distinct from general page-load blocking. Retrying immediately
        # against an active rate limit just wastes another request into the
        # same window, so check for this signal BEFORE deciding to retry.
        try:
            page.wait_for_selector(
                "button:has-text('Collection'), button:has-text('Get it')",
                timeout=8000,
            )
        except Exception:
            # NOTE: search page.content() (raw HTML source), not
            # page.locator("body").inner_text() (visible rendered text only).
            # Live evidence showed "Too Many Requests" present in the raw
            # HTML but NOT detected via inner_text() — the text is likely
            # inside a hidden toast/notification element or an embedded data
            # script, not currently-visible rendered text. page.content()
            # is what our own diagnostic grep confirmed contains the string,
            # so detection must search the same thing to be reliable.
            html_content = ""
            try:
                html_content = page.content()
            except Exception:
                pass
            if "too many requests" in html_content.lower():
                rate_limited = True
                log("Stock-check endpoint returned 'Too Many Requests' — a server-side "
                    "rate limit specific to this endpoint. Skipping immediate retry "
                    "(retrying now would just hit the same limit again).")
            else:
                log("Stock widget did not appear within 8s — retrying Check click once")
                try:
                    check_btn.first.click(timeout=5000)
                    page.wait_for_selector(
                        "button:has-text('Collection'), button:has-text('Get it')",
                        timeout=8000,
                    )
                    log("Stock widget appeared after retry")
                except Exception:
                    html_content_retry = ""
                    try:
                        html_content_retry = page.content()
                    except Exception:
                        pass
                    if "too many requests" in html_content_retry.lower():
                        rate_limited = True
                        log("Retry also hit 'Too Many Requests' — confirmed rate limit, not a fluke.")
                    else:
                        log("Stock widget still absent after retry — proceeding with whatever is on the page")
                    page.wait_for_timeout(1500)

        coll_loc = page.locator("button:has-text('Collection')")
        coll_texts = coll_loc.all_text_contents()
        if coll_texts:
            log(f"Collection button candidates: {coll_texts}")
            match = next((t for t in coll_texts if "Available" in t), None)
            if match:
                collection_text = match.strip()
                collection_available = True
            else:
                # No candidate says "Available" — could genuinely be unavailable,
                # or a generic non-fulfilment link matched. Record what we saw
                # rather than silently guessing.
                collection_text = coll_texts[0].strip()
                collection_available = False

        deliv_loc = page.locator("button:has-text('Delivery')")
        deliv_texts = deliv_loc.all_text_contents()
        if deliv_texts:
            log(f"Delivery button candidates: {deliv_texts}")
            match = next((t for t in deliv_texts if "Get it" in t), None)
            if match:
                delivery_text = match.strip()
                delivery_available = True
            else:
                delivery_text = deliv_texts[0].strip()
                delivery_available = False

        # Diagnostic capture, tagged by confirmed cause where we have one.
        if not coll_texts and not delivery_available and screenshot_dir:
            tag = "STOCK_RATE_LIMITED" if rate_limited else "STOCK_WIDGET_EMPTY"
            save_screenshot(page, screenshot_dir, product_code, timestamp, tag)
            save_html_dump(page, screenshot_dir, product_code, timestamp, tag)

    except Exception as e:
        log(f"stock check error (non-fatal): {e}")

    return collection_available, collection_text, delivery_available, delivery_text, rate_limited


def append_csv_row(csv_path: str, row: dict) -> None:
    file_exists = os.path.exists(csv_path)
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def send_telegram(bot_token: str, chat_id: str, message: str) -> None:
    if not bot_token or not chat_id:
        log("Telegram not configured (missing bot token/chat id) — skipping notification")
        return
    import urllib.request
    import urllib.parse
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
    try:
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        log("Telegram notification sent")
    except Exception as e:
        log(f"Telegram send failed (non-fatal): {e}")


def wait_for_title(page, max_seconds: int = 20) -> None:
    """Akamai sometimes serves a small JS interstitial (empty <title>) that replaces
    itself with the real page within a few seconds. Wait for a non-empty title before
    judging the page. An 'Access Denied' page has a non-empty title, so genuine blocks
    do not incur this wait."""
    for _ in range(max_seconds):
        try:
            if page.title().strip():
                return
        except Exception:
            pass
        page.wait_for_timeout(1000)
    log(f"Title still empty after {max_seconds}s")


def run(url: str, postcode: str, csv_path: str, bot_token: str, chat_id: str,
        target_price: float | None = None, screenshot_dir: str | None = None) -> int:
    product_code = extract_product_code(url)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with Camoufox(
        proxy={"server": PROXY_SERVER},
        headless=True,
        os="linux",
        geoip=True,
    ) as browser:
        page = browser.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=45000)
        except Exception as e:
            log(f"FATAL: navigation failed: {e}")
            if screenshot_dir:
                save_screenshot(page, screenshot_dir, product_code, timestamp, "NAV_FAILED")
            return 1

        page.wait_for_timeout(2000)
        wait_for_title(page)
        dismiss_cookie_banner(page)

        if screenshot_dir:
            save_screenshot(page, screenshot_dir, product_code, timestamp, "loaded")

        blocked_patterns = [
            "access denied", "blocked", "bot detected", "verification required",
            "please verify", "are you a robot", "captcha", "cloudflare",
            "ddos protection", "checking your browser", "just a moment",
            "attention required",
        ]

        title = page.title()
        if any(p in title.lower() for p in blocked_patterns):
            log(f"WARNING: page title suggests a block/challenge page: {title!r} — retrying once after a short wait")
            if screenshot_dir:
                save_screenshot(page, screenshot_dir, product_code, timestamp, "BLOCKED_first_attempt")
            # Manual testing confirmed a plain reload clears this in practice —
            # this appears to be a transient/probabilistic block rather than a
            # durable ban, so one retry is worth attempting before giving up.
            page.wait_for_timeout(5000)
            try:
                page.reload(wait_until="networkidle", timeout=45000)
                page.wait_for_timeout(2000)
                wait_for_title(page)
                dismiss_cookie_banner(page)
            except Exception as e:
                log(f"Reload attempt failed: {e}")
            title = page.title()
            if any(p in title.lower() for p in blocked_patterns):
                log(f"WARNING: still blocked after retry: {title!r}")
                if screenshot_dir:
                    save_screenshot(page, screenshot_dir, product_code, timestamp, "BLOCKED_after_retry")
            else:
                log("Retry succeeded — block cleared")
                if screenshot_dir:
                    save_screenshot(page, screenshot_dir, product_code, timestamp, "loaded_after_retry")

        product_name = extract_product_name(page)
        list_price = extract_list_price(page)

        if product_name is None or list_price is None:
            log(f"FATAL: required fields missing (name={product_name!r}, price={list_price!r})")
            return 1

        discount_pct, promo_code = extract_promo(page)
        effective_price = (
            round(list_price * (1 - discount_pct / 100), 2)
            if discount_pct is not None
            else list_price
        )

        coll_avail, coll_text, deliv_avail, deliv_text, stock_rate_limited = check_stock(
            page, postcode, screenshot_dir=screenshot_dir, product_code=product_code, timestamp=timestamp
        )

    price_alert = (
        target_price is not None and effective_price <= target_price
    )

    row = {
        "timestamp_utc": timestamp,
        "product_code": product_code,
        "product_url": url,
        "product_name": product_name,
        "list_price": f"{list_price:.2f}",
        "discount_pct": f"{discount_pct:.1f}" if discount_pct is not None else "",
        "promo_code": promo_code or "",
        "effective_price": f"{effective_price:.2f}",
        "target_price": f"{target_price:.2f}" if target_price is not None else "",
        "price_alert": "YES" if price_alert else "",
        "collection_available": "" if coll_avail is None else ("YES" if coll_avail else "NO"),
        "collection_text": coll_text,
        "delivery_available": "" if deliv_avail is None else ("YES" if deliv_avail else "NO"),
        "delivery_text": deliv_text,
        "stock_rate_limited": "YES" if stock_rate_limited else "",
        "postcode": postcode,
    }
    append_csv_row(csv_path, row)
    log(f"Row appended: {row}")

    def fmt_avail(avail: bool | None) -> str:
        if stock_rate_limited:
            return "RL"  # rate-limited — distinct from a genuine "unknown" ?
        if avail is None:
            return "?"
        return "YES" if avail else "NO"

    msg = (
        f"{product_name} | Eff: £{effective_price:.2f} | List: £{list_price:.2f} | "
        f"Promo: {promo_code or 'None'} | "
        f"Coll: {fmt_avail(coll_avail)} | Del: {fmt_avail(deliv_avail)}"
        f"{' 🚨' if price_alert else ''}"
    )
    if price_alert:
        send_telegram(bot_token, chat_id, msg)
    else:
        log("No target price hit (or no target set) — Telegram notification skipped")
    print(msg)  # always to stdout, so cron logs still record every product every run

    return 0


def main():
    ap = argparse.ArgumentParser(description="Deterministic Argos price/stock checker")
    ap.add_argument("--url", required=True, help="Argos product URL")
    ap.add_argument("--postcode", required=True, help="Postcode for stock check")
    ap.add_argument(
        "--csv",
        default=os.environ.get("ARGOS_CSV_PATH", "/opt/data/home/argos_price_history.csv"),
        help="CSV output path",
    )
    ap.add_argument(
        "--telegram-bot-token",
        default=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        help="Telegram bot token (or set TELEGRAM_BOT_TOKEN env var)",
    )
    ap.add_argument(
        "--telegram-chat-id",
        default=os.environ.get("TELEGRAM_CHAT_ID", ""),
        help="Telegram chat id (or set TELEGRAM_CHAT_ID env var)",
    )
    ap.add_argument(
        "--target-price",
        type=float,
        default=None,
        help="If effective price drops to or below this, message gets a 🚨 alert suffix",
    )
    ap.add_argument(
        "--screenshot-dir",
        default=os.environ.get("ARGOS_SCREENSHOT_DIR", ""),
        help="If set, saves a full-page screenshot each run (and on suspected block pages)",
    )
    ap.add_argument(
        "--screenshot-retention-days",
        type=int,
        default=int(os.environ.get("ARGOS_SCREENSHOT_RETENTION_DAYS", "30")),
        help="Delete screenshots older than this many days (default 30)",
    )
    args = ap.parse_args()

    if args.screenshot_dir:
        cleanup_old_screenshots(args.screenshot_dir, args.screenshot_retention_days)

    exit_code = run(
        url=args.url,
        postcode=args.postcode,
        csv_path=args.csv,
        bot_token=args.telegram_bot_token,
        chat_id=args.telegram_chat_id,
        target_price=args.target_price,
        screenshot_dir=args.screenshot_dir or None,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
