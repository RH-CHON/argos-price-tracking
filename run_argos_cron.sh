#!/bin/sh
# Host-side wrapper: runs the Argos monitor container, logs to a dated file,
# and deletes log files older than 30 days. Call this from crontab instead
# of invoking `docker run` directly.
#
# Usage: run_argos_cron.sh [products_file]
#   With no argument: uses products.txt (the full list).
#   With an argument: uses that file instead (e.g. for batched runs) — the
#   file must live inside this same directory alongside the other scripts.
#
# Batched crontab example (5 batches spread across the day):
#   0 10 * * * /home/ubuntu/argos_monitor/run_argos_cron.sh products_batch_00.txt
#   0 13 * * * /home/ubuntu/argos_monitor/run_argos_cron.sh products_batch_01.txt
#   0 16 * * * /home/ubuntu/argos_monitor/run_argos_cron.sh products_batch_02.txt
#   0 19 * * * /home/ubuntu/argos_monitor/run_argos_cron.sh products_batch_03.txt
#   0 22 * * * /home/ubuntu/argos_monitor/run_argos_cron.sh products_batch_04.txt

set -eu

BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$BASE_DIR/logs"
LOG_RETENTION_DAYS=30

PRODUCTS_FILE_NAME="${1:-products.txt}"

mkdir -p "$LOG_DIR"

# Clean up log files older than retention period, before writing today's.
find "$LOG_DIR" -name 'argos_*.log' -type f -mtime "+$LOG_RETENTION_DAYS" -delete

# Batch identifier included in the log filename so parallel/staggered batches
# don't overwrite each other's log within the same day.
BATCH_TAG="$(basename "$PRODUCTS_FILE_NAME" .txt)"
LOG_FILE="$LOG_DIR/argos_$(date +%Y%m%d)_${BATCH_TAG}.log"

/usr/bin/docker run --rm --network hermes-net --cap-add=SYS_ADMIN \
  --env-file "$BASE_DIR/.env" \
  -e "ARGOS_PRODUCTS_FILE=/opt/data/home/$PRODUCTS_FILE_NAME" \
  -v "$BASE_DIR:/opt/data/home" \
  argos-monitor ./argos_run_all.sh >> "$LOG_FILE" 2>&1
