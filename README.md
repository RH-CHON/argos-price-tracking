# Argos Price & Stock Monitor

A personal Python automation project that tracks selected Argos products, records price history, and sends Telegram notifications. It runs in Docker and can be scheduled with cron on a Linux VPS.

## Features

- Reads product URLs and optional target prices from `products.txt`.
- Extracts product names, list prices and advertised percentage promotions; calculates an **estimated** effective price.
- Checks collection and delivery availability for a configured postcode, recording unknown or rate-limited results separately.
- Appends timestamped observations to `argos_price_history.csv` and sends Telegram alerts when a target price is reached.
- Sends one summary message after each batch, with success, failure and alert counts.
- Includes `argos_lowest_price.py` to report each product's lowest recorded effective price.

## Tech stack

Python, Camoufox (browser automation), CSV, shell scripts, Docker, Linux cron and Telegram Bot API.

## Setup and usage

**Prerequisites:** Docker on Linux. This version is configured for an existing Docker network named `hermes-net` and a separate SOCKS proxy reachable as `xray-client:1080`. It is **not standalone** without that infrastructure. The supplied wrapper also requests the `SYS_ADMIN` container capability; review that requirement before running.

1. Copy `.env.example` to `.env`. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and `ARGOS_POSTCODE`. Never commit `.env`.
2. Add products to `products.txt`, one per line, using `URL,TARGET_PRICE` (leave the price blank to disable threshold alerts). For example:

   ```text
   https://www.argos.co.uk/product/REPLACE_WITH_PRODUCT_ID,100
   ```

3. Build and run from the project directory:

   ```bash
   docker build -t argos-monitor .
   chmod +x run_argos_cron.sh
   ./run_argos_cron.sh
   ```

4. To schedule checks, add the host wrapper to your crontab (`crontab -e`), adjusting the path and frequency:

   ```cron
   0 9 * * * /path/to/argos-monitor/run_argos_cron.sh
   ```

5. To inspect historical lows after collecting observations:

   ```bash
   python3 argos_lowest_price.py --csv argos_price_history.csv
   ```

The host wrapper stores logs in `logs/`, deletes logs older than 30 days, and mounts the project directory for CSV output. Optional screenshots and HTML diagnostics are stored in `screenshots/` when enabled.

## Limitations and safety

This is a personal, non-commercial prototype, **not an official Argos API integration**. It extracts data from webpages, so page changes, access restrictions and rate limiting can affect results. Promotion-based effective prices are estimates, not guaranteed checkout prices; stock availability may be unknown. Avoid excessive requests and follow the website's applicable terms.

Keep Telegram credentials, postcodes, logs, screenshots and collected data out of public commits. If credentials were ever committed to Git history, revoke and replace them before publishing a clean repository.
