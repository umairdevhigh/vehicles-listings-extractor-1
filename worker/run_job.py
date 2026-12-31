import argparse
import base64
import json
import logging
import os
import time
import zipfile

import requests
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

GH_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GH_REPO = os.getenv("GITHUB_REPO", "").strip()
GH_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

_SHA_CACHE = {}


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


def _gh_headers():
    return {
        "Authorization": f"Bearer {GH_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _gh_put_file(path, content_bytes, message):
    """PUT file to GitHub with SHA caching (1 API call per update after first)."""
    if not (GH_TOKEN and GH_REPO):
        return False
    try:
        api = f"https://api.github.com/repos/{GH_REPO}/contents/{path}"
        payload = {
            "message": message,
            "content": base64.b64encode(content_bytes).decode("ascii"),
            "branch": GH_BRANCH,
        }
        if path in _SHA_CACHE:
            payload["sha"] = _SHA_CACHE[path]
        else:
            r = requests.get(api, params={"ref": GH_BRANCH}, headers=_gh_headers(), timeout=20)
            if r.status_code == 200:
                _SHA_CACHE[path] = r.json().get("sha")
                payload["sha"] = _SHA_CACHE[path]

        pr = requests.put(api, headers=_gh_headers(), json=payload, timeout=30)
        if pr.status_code in (200, 201):
            _SHA_CACHE[path] = pr.json().get("content", {}).get("sha")
            return True

        # Stale sha → refresh and retry once
        if pr.status_code in (409, 422):
            r = requests.get(api, params={"ref": GH_BRANCH}, headers=_gh_headers(), timeout=20)
            if r.status_code == 200:
                _SHA_CACHE[path] = r.json().get("sha")
                payload["sha"] = _SHA_CACHE[path]
            pr2 = requests.put(api, headers=_gh_headers(), json=payload, timeout=30)
            if pr2.status_code in (200, 201):
                _SHA_CACHE[path] = pr2.json().get("content", {}).get("sha")
                return True
            logging.warning("Progress push retry failed: %s", pr2.status_code)
        else:
            logging.warning("Progress push failed (%s): %s", pr.status_code, pr.text[:200])
        return False
    except Exception as exc:
        logging.warning("Progress push exception: %s", exc)
        return False


def write_progress(progress_path, payload):
    if not (GH_TOKEN and GH_REPO):
        return
    try:
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        _gh_put_file(
            progress_path,
            data,
            f"Progress: {payload.get('processed')}/{payload.get('total')} [skip ci]",
        )
    except Exception:
        pass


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

    basename = os.path.basename(args.job)
    job_id = basename.replace(".json", "")
    if job_id.startswith("job_"):
        job_id = job_id[4:]
    progress_path = f"jobs/progress_{job_id}.json"

    total = len(batch)
    processed = 0
    done_cnt = 0
    sold_cnt = 0
    failed_cnt = 0
    done_urls_all = []
    sold_urls_all = []
    failed_urls_all = []
    pending_urls = list(batch)

    def push_progress(completed=False):
        payload = {
            "job_id": job_id,
            "total": total,
            "processed": processed,
            "done": done_cnt,
            "sold": sold_cnt,
            "failed": failed_cnt,
            "pending": max(0, total - processed),
            "done_urls": done_urls_all,
            "sold_urls": sold_urls_all,
            "failed_urls": failed_urls_all,
            "pending_urls": pending_urls if not completed else [],
            "completed": completed,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        write_progress(progress_path, payload)

    logging.info("Batch start=%s size=%s total_urls=%s", start, size, len(urls))

    push_progress(False)
    last_push = time.time()

    all_rows = []
    all_sold = []
    all_failed = []
    all_done = []

    for idx, url in enumerate(batch, 1):
        rows, sold, failed, done = [], [], [], []
        try:
            polite_sleep(settings)
            rows, sold, failed, done = process_input_url(url, settings, output_dir)
        except Exception as exc:
            logging.exception("Input failed %s | %s", url, exc)
            failed = [url]

        all_rows.extend(rows)
        all_sold.extend(sold)
        all_failed.extend(failed)
        all_done.extend(done)

        processed += 1
        if rows or done:
            done_cnt += 1
            done_urls_all.append(url)
        elif sold:
            sold_cnt += 1
            sold_urls_all.extend(sold)
        else:
            failed_cnt += 1
            failed_urls_all.extend(failed or [url])

        pending_urls = batch[idx:]

        # Adaptive throttle:
        # - Small batches (<=500): push after every URL for real-time updates
        # - Large batches: push every 30s to stay under GitHub API rate limits
        if total <= 500:
            should_push = True
        else:
            should_push = (time.time() - last_push > 30)

        if should_push or idx == total:
            push_progress(False)
            last_push = time.time()

    pending_urls = []
    push_progress(True)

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
