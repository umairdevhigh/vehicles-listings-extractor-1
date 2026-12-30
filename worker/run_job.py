import argparse
import json
import logging
import os
import zipfile

from bs4 import BeautifulSoup

from .constants import NOT_AVAILABLE
from .csv_writer import write_csv
from .fetcher import fetch_html, polite_sleep, FetchError
from .images import process_vehicle_images
from .parser import (
    build_vehicle_row,
    discover_vehicle_links,
    looks_like_vehicle_url,
)
from .utils import vehicle_code


BAD_TITLE_MARKERS = (
    "403 forbidden", "404 not found", "access denied", "just a moment",
    "attention required", "captcha", "not found", "forbidden", "error",
    "javascript is disabled", "enable javascript", "please enable", "blocked",
)


def is_bad_title(title):
    t = (title or "").strip().lower()
    if not t or t == NOT_AVAILABLE.lower():
        return True
    return any(marker in t for marker in BAD_TITLE_MARKERS)


def setup_logging(output_dir):
    os.makedirs(output_dir, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(os.path.join(output_dir, "run.log"), encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def finalize_row(row, image_urls, config, output_dir):
    code = vehicle_code(row["source_url"])
    saved_urls, saved_files = process_vehicle_images(
        image_urls, code, config, output_dir
    )
    if saved_urls:
        row["image_urls"] = "|".join(saved_urls)
        row["image_files"] = "|".join(saved_files)
    else:
        row["image_urls"] = NOT_AVAILABLE
        row["image_files"] = NOT_AVAILABLE
    return row


def process_single_vehicle(url, config, output_dir):
    """Returns (row_or_None, sold_url_or_None, failed_url_or_None)."""
    html, final_url, method = fetch_html(url, config)
    logging.info("Fetched vehicle %s via %s", final_url, method)

    row, image_urls = build_vehicle_row(final_url, html, config)
    if row is None:
        logging.info("SKIPPED (sold/unavailable): %s", final_url)
        return None, final_url, None

    if is_bad_title(row.get("title")):
        raise FetchError(f"blocked/invalid page parsed: {row.get('title')}")

    return finalize_row(row, image_urls, config, output_dir), None, None


def process_input_url(url, config, output_dir):
    """Returns (rows, sold_urls, failed_urls, done_urls)."""
    rows, sold_urls, failed_urls, done_urls = [], [], [], []

    try:
        html, final_url, method = fetch_html(url, config)
    except FetchError as exc:
        logging.warning("Input fetch failed %s | %s", url, exc)
        return rows, sold_urls, [url], done_urls

    logging.info("Fetched input %s via %s", final_url, method)
    soup = BeautifulSoup(html, "lxml")
    links = discover_vehicle_links(soup, final_url)

    if looks_like_vehicle_url(final_url) or not links:
        logging.info("Treating as vehicle: %s", final_url)
        try:
            row, image_urls = build_vehicle_row(final_url, html, config)
        except Exception as exc:
            logging.exception("Parse failed %s | %s", final_url, exc)
            failed_urls.append(final_url)
            return rows, sold_urls, failed_urls, done_urls

        if row is None:
            logging.info("SKIPPED (sold/unavailable): %s", final_url)
            sold_urls.append(final_url)
            return rows, sold_urls, failed_urls, done_urls

        if is_bad_title(row.get("title")):
            logging.warning("Invalid page parsed: %s", row.get("title"))
            failed_urls.append(final_url)
            return rows, sold_urls, failed_urls, done_urls

        rows.append(finalize_row(row, image_urls, config, output_dir))
        done_urls.append(url)
        return rows, sold_urls, failed_urls, done_urls

    logging.info("Treating as category: %s | links=%s", final_url, len(links))
    max_links = int(config.get("max_links_per_category", 200))
    for link in links[:max_links]:
        try:
            polite_sleep(config)
            row, sold_url, failed_url = process_single_vehicle(link, config, output_dir)
            if row is not None:
                rows.append(row)
                done_urls.append(link)
            elif sold_url:
                sold_urls.append(sold_url)
            elif failed_url:
                failed_urls.append(failed_url)
        except FetchError as exc:
            logging.warning("Fetch failed %s | %s", link, exc)
            failed_urls.append(link)
        except Exception as exc:
            logging.exception("Parse failed %s | %s", link, exc)
            failed_urls.append(link)

    return rows, sold_urls, failed_urls, done_urls


def build_zip(output_dir):
    image_dir = os.path.join(output_dir, "images")
    zip_path = os.path.join(output_dir, "vehicle_images.zip")
    if not os.path.isdir(image_dir):
        logging.warning("No images directory found")
        return None
    files = [f for f in os.listdir(image_dir) if os.path.isfile(os.path.join(image_dir, f))]
    if not files:
        logging.warning("No images downloaded, ZIP not created")
        return None
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_name in files:
            archive.write(os.path.join(image_dir, file_name), arcname=file_name)
    logging.info("ZIP created with %s images", len(files))
    return zip_path


def write_url_list(path, urls):
    with open(path, "w", encoding="utf-8") as f:
        for u in urls:
            f.write(u + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--size", type=int, default=500)
    args = parser.parse_args()

    with open(args.job, "r", encoding="utf-8") as file:
        job = json.load(file)

    urls = job.get("urls", [])
    settings = job.get("settings", {})
    start = args.start or int(job.get("batch_start", 0))
    size = args.size or int(job.get("batch_size", 500))
    batch = urls[start : start + size]
    output_dir = job.get("output_dir", "output")
    setup_logging(output_dir)

    logging.info("Batch start=%s size=%s total_urls=%s", start, size, len(urls))

    all_rows = []
    all_sold = []
    all_failed = []
    all_done = []

    for url in batch:
        try:
            polite_sleep(settings)
            rows, sold, failed, done = process_input_url(url, settings, output_dir)
            all_rows.extend(rows)
            all_sold.extend(sold)
            all_failed.extend(failed)
            all_done.extend(done)
        except Exception as exc:
            logging.exception("Input failed %s | %s", url, exc)
            all_failed.append(url)

    csv_path = os.path.join(output_dir, "vehicles.csv")
    write_csv(all_rows, csv_path)

    write_url_list(os.path.join(output_dir, "sold_urls.txt"), all_sold)
    write_url_list(os.path.join(output_dir, "failed_urls.txt"), all_failed)
    write_url_list(os.path.join(output_dir, "done_urls.txt"), all_done)

    zip_path = build_zip(output_dir)

    logging.info("CSV written: %s | rows=%s", csv_path, len(all_rows))
    logging.info("Done=%s Sold=%s Failed=%s", len(all_done), len(all_sold), len(all_failed))
    logging.info("ZIP written: %s", zip_path or "no images")


if __name__ == "__main__":
    main()
