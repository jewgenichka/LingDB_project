"""Import the legacy Nodul ban-list CSV into the bot's persistent SQLite DB.

For a Google Sheets export where Telegram IDs were in column B, use the default
column. If the CSV contains only IDs in column A, pass --column 1.
"""

import argparse
import csv

from moderation import add_ban, ensure_moderation_tables


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", help="CSV export of the legacy ban list")
    parser.add_argument(
        "--column", type=int, default=2,
        help="1-based ID column (default: 2, matching the legacy Sheet column B)",
    )
    args = parser.parse_args()
    if args.column < 1:
        parser.error("--column must be at least 1")

    ensure_moderation_tables()
    imported = skipped = 0
    with open(args.csv_file, encoding="utf-8-sig", newline="") as file:
        for row in csv.reader(file):
            index = args.column - 1
            if not row:
                skipped += 1
                continue
            if index >= len(row) and len(row) == 1:
                index = 0
            if index >= len(row):
                skipped += 1
                continue
            raw = row[index].strip()
            try:
                user_id = int(raw)
                if user_id <= 0:
                    raise ValueError
            except ValueError:
                skipped += 1
                continue
            if add_ban(user_id, reason="Imported from legacy Nodul list"):
                imported += 1
            else:
                skipped += 1
    print(f"Import complete. New bans: {imported}; skipped/header/duplicates: {skipped}.")


if __name__ == "__main__":
    main()
