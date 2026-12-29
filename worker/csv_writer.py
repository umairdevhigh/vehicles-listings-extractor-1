import csv

from .constants import CSV_COLUMNS, NOT_AVAILABLE


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()

        for row in rows:
            for column in CSV_COLUMNS:
                row.setdefault(column, NOT_AVAILABLE)

            # Admin ke liye hamesha khali
            row["admin_stock_id"] = ""
            row["stock_owner"] = ""

            writer.writerow(row)
