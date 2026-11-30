#!/usr/bin/env python3
"""
Query the Argos price-history CSV for the lowest effective price seen
per product. Read-only — safe to run any time, independent of the
collection job.

Usage:
    python3 argos_lowest_price.py [--csv /opt/data/home/argos_price_history.csv]
"""
import argparse
import csv
import os


def lowest_price_per_product(csv_path: str) -> dict:
    lowest = {}
    if not os.path.exists(csv_path):
        return lowest
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                price = float(row["effective_price"])
            except (KeyError, ValueError):
                continue
            code = row.get("product_code", "unknown")
            if code not in lowest or price < lowest[code]["effective_price"]:
                lowest[code] = {**row, "effective_price": price}
    return lowest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--csv",
        default=os.environ.get("ARGOS_CSV_PATH", "/opt/data/home/argos_price_history.csv"),
    )
    args = ap.parse_args()

    results = lowest_price_per_product(args.csv)
    if not results:
        print("No data found (empty or missing CSV).")
        return

    for code, row in sorted(results.items()):
        print(
            f"{row.get('product_name', '?')} ({code}): "
            f"lowest £{row['effective_price']:.2f} on {row.get('timestamp_utc', '?')} "
            f"[promo: {row.get('promo_code') or 'none'}]"
        )


if __name__ == "__main__":
    main()
