import random
import time

import requests
from bs4 import BeautifulSoup

from .constants import USER_AGENTS


class FetchError(Exception):
    pass


def _headers():
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }


def _looks_blocked(text):
    low = (text or "").lower()
    return any(
        x in low
        for x in (
            "just a moment",
            "cf-chl",
            "attention required",
            "access denied",
            "captcha",
        )
    )


def fetch_html(url, config):
    timeout = int(config.get("timeout", 30))
    last_error = None

    # 1) requests
    try:
        response = requests.get(url, headers=_headers(), timeout=timeout)
        if response.status_code == 200 and not _looks_blocked(response.text):
            return response.text, response.url, "requests"
        last_error = f"requests HTTP {response.status_code}"
    except Exception as exc:
        last_error = f"requests error: {exc}"

    # 2) curl_cffi (TLS fingerprint)
    if config.get("use_curl_cffi", True):
        try:
            from curl_cffi import requests as curl_requests
            response = curl_requests.get(
                url,
                headers=_headers(),
                impersonate="chrome",
                timeout=timeout,
            )
            if response.status_code == 200 and not _looks_blocked(response.text):
                return response.text, str(response.url), "curl_cffi"
            last_error = f"curl_cffi HTTP {response.status_code}"
        except Exception as exc:
            last_error = f"curl_cffi error: {exc}"

    # 3) Playwright
    if config.get("use_playwright", True):
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                context = browser.new_context(
                    user_agent=random.choice(USER_AGENTS),
                    locale="en-US",
                )
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(2500)
                html = page.content()
                final_url = page.url
                browser.close()
            if not _looks_blocked(html):
                return html, final_url, "playwright"
            last_error = "playwright blocked"
        except Exception as exc:
            last_error = f"playwright error: {exc}"

    raise FetchError(last_error or "fetch failed")


def fetch_bytes(url, config):
    timeout = int(config.get("timeout", 30))
    headers = _headers()
    headers["Referer"] = config.get("referer", url)

    try:
        response = requests.get(url, headers=headers, timeout=timeout)
        if response.status_code == 200 and response.content:
            return response.content
    except Exception:
        pass

    try:
        from curl_cffi import requests as curl_requests
        response = curl_requests.get(
            url,
            headers=headers,
            impersonate="chrome",
            timeout=timeout,
        )
        if response.status_code == 200 and response.content:
            return response.content
    except Exception:
        pass

    raise FetchError(f"image fetch failed: {url}")


def polite_sleep(config):
    low = float(config.get("delay_min", 1.5))
    high = float(config.get("delay_max", 4.0))
    if high < low:
        high = low
    time.sleep(random.uniform(low, high))