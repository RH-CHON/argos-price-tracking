#!/usr/bin/env python3
"""
Sends a single once-daily summary Telegram message after argos_run_all.sh
finishes checking every product. Kept as a standalone script (rather than
importing from argos_check.py) since it only needs the Telegram-send logic,
not any of the per-product browser/extraction code.

Usage:
    python3 argos_send_summary.py \
        --telegram-bot-token "$TELEGRAM_BOT_TOKEN" \
        --telegram-chat-id "$TELEGRAM_CHAT_ID" \
        --total 85 --success 83 --failures 2 --alerts 3 \
        --alert-details "Product A; Product B; Product C" \
        --failure-details "Product X; Product Y"
"""
import argparse
import sys
import urllib.parse
import urllib.request


def send_telegram(bot_token: str, chat_id: str, message: str) -> None:
    if not bot_token or not chat_id:
        print("Telegram not configured — summary not sent", file=sys.stderr)
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
    try:
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        print("Summary sent", file=sys.stderr)
    except Exception as e:
        print(f"Summary send failed (non-fatal): {e}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--telegram-bot-token", required=True)
    ap.add_argument("--telegram-chat-id", required=True)
    ap.add_argument("--total", type=int, required=True)
    ap.add_argument("--success", type=int, required=True)
    ap.add_argument("--failures", type=int, required=True)
    ap.add_argument("--alerts", type=int, required=True)
    ap.add_argument("--rate-limited", type=int, default=0,
                     help="Products where the stock-check endpoint returned 'Too Many Requests'")
    ap.add_argument("--alert-details", default="", help="Semicolon-separated product names that hit their target")
    ap.add_argument("--failure-details", default="", help="Semicolon-separated product names/URLs that failed")
    ap.add_argument("--rate-limited-details", default="", help="Semicolon-separated product URLs that were stock-rate-limited")
    args = ap.parse_args()

    lines = [
        f"📋 Daily Argos check: {args.success}/{args.total} checked OK, "
        f"{args.alerts} target(s) hit, {args.failures} failure(s), "
        f"{args.rate_limited} stock-check rate-limited"
    ]
    if args.alerts and args.alert_details:
        lines.append("🚨 Alerts: " + args.alert_details)
    if args.failures and args.failure_details:
        lines.append("⚠️ Failed: " + args.failure_details)
    if args.rate_limited and args.rate_limited_details:
        lines.append("⏳ Stock unknown (rate-limited): " + args.rate_limited_details)

    send_telegram(args.telegram_bot_token, args.telegram_chat_id, "\n".join(lines))


if __name__ == "__main__":
    main()
