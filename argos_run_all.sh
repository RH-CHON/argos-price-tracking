#!/bin/sh
# Runs argos_check.py for each product listed in products.txt, sequentially,
# with a randomized delay between products. Sends a per-product Telegram
# alert only when that product's target price is hit (handled inside
# argos_check.py itself), plus ONE summary Telegram message at the end of
# the whole run, regardless of whether any alerts fired.
#
# products.txt format: URL,TARGET_PRICE   (TARGET_PRICE optional, leave blank)
#
# Requires TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID already exported in the
# environment (passed via --env-file at `docker run` time).

set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
POSTCODE="${ARGOS_POSTCODE:?Set ARGOS_POSTCODE in .env}"
DELAY_MIN_SECONDS="${ARGOS_DELAY_MIN_SECONDS:-15}"
DELAY_MAX_SECONDS="${ARGOS_DELAY_MAX_SECONDS:-45}"
PRODUCTS_FILE="${ARGOS_PRODUCTS_FILE:-$SCRIPT_DIR/products.txt}"

random_delay() {
  python3 -c "import random; print(round(random.uniform($DELAY_MIN_SECONDS, $DELAY_MAX_SECONDS), 1))"
}

total_count=0
success_count=0
failure_count=0
alert_count=0
ratelimited_count=0
alert_list=""
failure_list=""
ratelimited_list=""

while IFS=, read -r url target_price _rest; do
  case "$url" in
    ""|\#*) continue ;;
  esac
  url="$(echo "$url" | xargs)"
  target_price="$(echo "${target_price:-}" | xargs)"

  echo "=== Checking $url (target: ${target_price:-none}) ==="

  # Temporarily disable `set -e` for this call so a nonzero exit doesn't
  # abort the whole run — we need to keep going and tally the failure.
  set +e
  if [ -n "$target_price" ]; then
    output="$(python3 "$SCRIPT_DIR/argos_check.py" --url "$url" --postcode "$POSTCODE" --target-price "$target_price" --screenshot-dir "${ARGOS_SCREENSHOT_DIR:-}" 2>&1)"
  else
    output="$(python3 "$SCRIPT_DIR/argos_check.py" --url "$url" --postcode "$POSTCODE" --screenshot-dir "${ARGOS_SCREENSHOT_DIR:-}" 2>&1)"
  fi
  exit_code=$?
  set -e

  echo "$output"  # preserve full per-product log in the outer log file
  total_count=$((total_count + 1))

  # Stock-check rate limiting is a soft/partial failure — the overall price
  # check still succeeds (exit 0), so this is checked independently of the
  # success/failure branch below, not folded into either count silently.
  if printf '%s' "$output" | grep -qi 'too many requests'; then
    ratelimited_count=$((ratelimited_count + 1))
    ratelimited_list="${ratelimited_list}${ratelimited_list:+; }${url}"
  fi

  if [ "$exit_code" -eq 0 ]; then
    success_count=$((success_count + 1))
    final_line="$(printf '%s\n' "$output" | grep ' | Eff: ' | tail -n1 || true)"
    if printf '%s' "$final_line" | grep -q '🚨'; then
      alert_count=$((alert_count + 1))
      name_part="$(printf '%s' "$final_line" | sed 's/ | Eff:.*//')"
      alert_list="${alert_list}${alert_list:+; }${name_part}"
    fi
  else
    failure_count=$((failure_count + 1))
    failure_list="${failure_list}${failure_list:+; }${url}"
    echo "!!! Failed for $url (exit $exit_code) -- continuing to next product"
  fi

  delay="$(random_delay)"
  echo "--- waiting ${delay}s before next product ---"
  sleep "$delay"
done < "$PRODUCTS_FILE"

echo "=== Run complete: $success_count/$total_count OK, $alert_count alert(s), $ratelimited_count stock-rate-limited, $failure_count failure(s) ==="

python3 "$SCRIPT_DIR/argos_send_summary.py" \
  --telegram-bot-token "${TELEGRAM_BOT_TOKEN:-}" \
  --telegram-chat-id "${TELEGRAM_CHAT_ID:-}" \
  --total "$total_count" \
  --success "$success_count" \
  --failures "$failure_count" \
  --alerts "$alert_count" \
  --rate-limited "$ratelimited_count" \
  --alert-details "$alert_list" \
  --failure-details "$failure_list" \
  --rate-limited-details "$ratelimited_list"
