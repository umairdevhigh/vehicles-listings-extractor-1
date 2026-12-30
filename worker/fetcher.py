import random
import time
from urllib.parse import urlparse, urlunparse, quote

import requests
from bs4 import BeautifulSoup

from .constants import USER_AGENTS


class FetchError(Exception):
    pass


BLOCK_TERMS = (
    "just a moment...",
    "checking your browser before accessing",
    "cf-browser-verification",
    "cf-chl",
    "__cf_chl",
    "attention required! | cloudflare",
    "sorry, you have been blocked",
    "access denied |",
    "403 forbidden",
    "404 not found",
    "request blocked",
    "bot protection",
    "ddos protection by",
    "incapsula incident id",
    "akamai bot manager",
    "enable javascript and cookies to continue",
    "javascript is disabled",
    "please enable javascript",
    "enable javascript to run",
)

CF_CHALLENGE_TERMS = (
    "just a moment",
    "checking your browser",
    "cf-browser-verification",
    "cf-chl",
    "__cf_chl",
    "please wait",
    "verifying you are human",
    "cloudflare",
)

CURL_IMPERSONATIONS = (
    "chrome124",
    "chrome120",
    "chrome110",
    "chrome104",
    "safari17_0",
    "edge101",
)

SPA_SITES = ("guazi.com", "kaidee.com")


def _headers(referer=None):
    headers = {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    }
    if referer:
        headers["Referer"] = referer
        headers["Sec-Fetch-Site"] = "same-origin"
    return headers


def _looks_blocked(html, status=None):
    if status is not None and status >= 400:
        return True
    low = (html or "").lower()
    if not low.strip():
        return True
    if any(term in low for term in BLOCK_TERMS):
        return True

    try:
        soup = BeautifulSoup(html, "lxml")
        title = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
        if any(
            x in title
            for x in (
                "403 forbidden",
                "404 not found",
                "access denied",
                "just a moment",
                "attention required",
                "blocked",
                "captcha",
                "javascript is disabled",
                "enable javascript",
            )
        ):
            return True

        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        visible = soup.get_text(" ", strip=True)
        if len(visible) < 80:
            return True
    except Exception:
        pass

    return False


def _looks_like_cf_challenge(html, status=None):
    if status in (403, 429, 503):
        return True
    low = (html or "").lower()
    return any(term in low for term in CF_CHALLENGE_TERMS)


def _google_translate_url(url):
    parsed = urlparse(url)
    if not parsed.netloc:
        return None
    translate_host = parsed.netloc.replace(".", "-") + ".translate.goog"
    query = parsed.query
    sep = "&" if query else ""
    new_query = f"{query}{sep}_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=en"
    return urlunparse(
        (parsed.scheme or "https", translate_host, parsed.path, "", new_query, "")
    )


def _fetch_direct(url, timeout):
    response = requests.get(url, headers=_headers(), timeout=timeout)
    if response.status_code == 200 and not _looks_blocked(response.text, response.status_code):
        return response.text, response.url, "requests"
    raise FetchError(f"requests blocked/failed HTTP {response.status_code}")


def _fetch_curl(url, timeout):
    from curl_cffi import requests as curl_requests

    errors = []
    for imp in CURL_IMPERSONATIONS:
        try:
            response = curl_requests.get(
                url, headers=_headers(), impersonate=imp, timeout=timeout
            )
            if response.status_code == 200 and not _looks_blocked(response.text, response.status_code):
                return response.text, str(response.url), f"curl_cffi({imp})"
            errors.append(f"{imp}: HTTP {response.status_code}")
        except Exception as exc:
            errors.append(f"{imp}: {str(exc)[:60]}")

    raise FetchError(f"curl_cffi failed | {' ; '.join(errors[:3])}")


def _dismiss_popups(page):
    button_texts = [
        "Accept", "Accept All", "Accept Cookies", "I Agree", "Agree",
        "Got it", "OK", "Allow All", "Allow", "Close", "No thanks",
        "Dismiss", "×", "✕",
    ]
    for text in button_texts:
        try:
            loc = page.get_by_role("button", name=text, exact=False)
            if loc.count() > 0:
                first = loc.first
                if first.is_visible():
                    first.click(timeout=1500)
                    page.wait_for_timeout(300)
        except Exception:
            pass

    try:
        page.evaluate(
            """
            () => {
                const selectors = [
                    '#onetrust-consent-sdk',
                    '.onetrust-pc-dark-filter',
                    '[id*="cookie"]', '[class*="cookie"]',
                    '[id*="consent"]', '[class*="consent"]',
                    '[id*="gdpr"]', '[class*="gdpr"]',
                    '[class*="modal"]', '[class*="popup"]',
                    '[class*="overlay"]', '[class*="chat"]',
                    '[id*="chat"]', '[class*="intercom"]',
                    '.fade.show', '.modal-backdrop'
                ];
                selectors.forEach(sel => {
                    document.querySelectorAll(sel).forEach(el => {
                        const s = (el.innerText || '').toLowerCase();
                        if (
                            s.includes('cookie') || s.includes('consent') ||
                            s.includes('privacy') || s.includes('accept') ||
                            s.includes('chat') || s.includes('live chat') ||
                            s.includes('subscribe') || el.className.includes('modal')
                        ) {
                            try { el.remove(); } catch(e) {}
                        }
                    });
                });
                document.body.style.overflow = 'auto';
                document.documentElement.style.overflow = 'auto';
            }
            """
        )
    except Exception:
        pass


def _human_like_behavior(page):
    try:
        for _ in range(random.randint(1, 3)):
            x = random.randint(100, 900)
            y = random.randint(100, 600)
            page.mouse.move(x, y, steps=random.randint(3, 8))
            page.wait_for_timeout(random.randint(200, 600))
    except Exception:
        pass

    try:
        scroll = random.randint(200, 600)
        page.evaluate(f"window.scrollBy(0, {scroll})")
        page.wait_for_timeout(random.randint(300, 800))
    except Exception:
        pass

    try:
        page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass


def _wait_for_cf_challenge(page, max_wait_sec=18):
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        try:
            html = page.content()
            if not _looks_like_cf_challenge(html, None):
                return True
        except Exception:
            pass
        try:
            page.wait_for_timeout(1500)
        except Exception:
            time.sleep(1.5)
    return False


def _is_spa_site(url):
    netloc = urlparse(url).netloc.lower()
    return any(s in netloc for s in SPA_SITES)


def _click_kaidee_see_more(page):
    """Kaidee par 'See more (+7)' button click karo taaki hidden specs DOM me aa jayein."""
    try:
        clicked = page.evaluate(
            """
            () => {
                const all = Array.from(document.querySelectorAll('button, a, div, span'));
                for (const el of all) {
                    const txt = (el.innerText || '').trim();
                    if (/^see\\s+more/i.test(txt) && txt.length < 40) {
                        try {
                            el.click();
                            return true;
                        } catch(e) {}
                    }
                }
                return false;
            }
            """
        )
        if clicked:
            page.wait_for_timeout(1200)
            return True
    except Exception:
        pass
    return False


def _fetch_playwright_once(url, config):
    from playwright.sync_api import sync_playwright

    netloc = urlparse(url).netloc.lower()
    is_spa = _is_spa_site(url)
    is_kaidee = "kaidee.com" in netloc
    timeout_ms = int(config.get("playwright_timeout_ms", 60000))
    wait_after = int(config.get("playwright_wait_ms", 3000))

    if is_spa:
        wait_after = max(wait_after, 6000)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--disable-features=IsolateOrigins,site-per-process",
                "--window-size=1366,768",
            ],
        )
        context = browser.new_context(
            user_agent=random.choice(USER_AGENTS),
            viewport={"width": 1366, "height": 768},
            locale="en-US",
            timezone_id="Asia/Bangkok",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            permissions=["geolocation"],
            device_scale_factor=1,
        )
        context.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = { runtime: {}, loadTimes: function() {}, csi: function() {}, app: {} };
            Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
            Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
            Object.defineProperty(navigator, 'permissions', {
                get: () => ({
                    query: (params) => Promise.resolve({ state: 'granted' })
                })
            });
            """
        )
        page = context.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            status = response.status if response else 200

            _wait_for_cf_challenge(page, max_wait_sec=18)
            page.wait_for_timeout(wait_after)

            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass

            _human_like_behavior(page)
            _dismiss_popups(page)
            page.wait_for_timeout(800)

            if is_spa:
                try:
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                    page.wait_for_timeout(1500)
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1500)
                    page.evaluate("window.scrollTo(0, 0)")
                except Exception:
                    pass

            if is_kaidee:
                _click_kaidee_see_more(page)
                try:
                    page.wait_for_timeout(1200)
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                    page.wait_for_timeout(1000)
                except Exception:
                    pass

            html = page.content()
            final_url = page.url
            browser.close()

            if _looks_blocked(html, status):
                raise FetchError("playwright blocked")

            return html, final_url, "playwright"

        except FetchError:
            try:
                browser.close()
            except Exception:
                pass
            raise
        except Exception as exc:
            try:
                browser.close()
            except Exception:
                pass
            raise FetchError(f"playwright error: {exc}")


def _fetch_playwright(url, config):
    attempts = int(config.get("playwright_attempts", 2))
    last_error = None

    for attempt in range(attempts):
        try:
            return _fetch_playwright_once(url, config)
        except Exception as exc:
            last_error = str(exc)
            if attempt < attempts - 1:
                time.sleep(random.uniform(8, 16))

    raise FetchError(f"playwright blocked after {attempts} attempts | {last_error}")


def _fetch_jina(url, timeout):
    jina_url = f"https://r.jina.ai/{url}"
    headers = {"Accept": "text/html,text/plain,*/*", "X-Return-Format": "html"}
    response = requests.get(jina_url, headers=headers, timeout=max(timeout, 60))
    text = response.text or ""
    if response.status_code == 200 and text:
        low = text.lower()
        if "javascript is disabled" in low or "enable javascript" in low:
            raise FetchError("jina JS-disabled shell")
        if len(text.strip()) < 250:
            raise FetchError("jina too short")
        if not any(tag in low for tag in ("<html", "<body", "<div", "<table")):
            raise FetchError("jina not html")
        if not _looks_blocked(text):
            return text, url, "jina"
    raise FetchError(f"jina blocked/failed HTTP {response.status_code}")


def _fetch_translate_proxy(url, timeout):
    t_url = _google_translate_url(url)
    if not t_url:
        raise FetchError("translate proxy url failed")
    response = requests.get(t_url, headers=_headers(), timeout=timeout)
    if response.status_code == 200 and not _looks_blocked(response.text, response.status_code):
        return response.text, url, "translate_proxy"
    raise FetchError(f"translate proxy blocked/failed HTTP {response.status_code}")


def fetch_html(url, config):
    timeout = int(config.get("timeout", 30))
    errors = []

    use_pw = config.get("use_playwright", True)
    use_curl = config.get("use_curl_cffi", True)

    def _skip():
        raise FetchError("disabled")

    steps = []

    if _is_spa_site(url) and use_pw:
        steps.append(lambda: _fetch_playwright(url, config))
        steps.append(lambda: _fetch_direct(url, timeout))
        if use_curl:
            steps.append(lambda: _fetch_curl(url, timeout))
        steps.append(lambda: _fetch_jina(url, timeout))
        steps.append(lambda: _fetch_translate_proxy(url, timeout))
    else:
        steps.append(lambda: _fetch_direct(url, timeout))
        if use_curl:
            steps.append(lambda: _fetch_curl(url, timeout))
        if use_pw:
            steps.append(lambda: _fetch_playwright(url, config))
        steps.append(lambda: _fetch_jina(url, timeout))
        steps.append(lambda: _fetch_translate_proxy(url, timeout))

    for step in steps:
        try:
            return step()
        except Exception as exc:
            errors.append(str(exc))

    raise FetchError(" | ".join(errors[-3:]))


def _fetch_image_proxy(url, timeout):
    for base in ("https://images.weserv.nl/?url=", "https://wsrv.nl/?url="):
        try:
            proxy_url = base + quote(url, safe="")
            response = requests.get(
                proxy_url,
                headers={"User-Agent": random.choice(USER_AGENTS)},
                timeout=max(timeout, 30),
            )
            if response.status_code == 200 and response.content:
                return response.content
        except Exception:
            continue
    raise FetchError(f"image proxy failed: {url}")


def fetch_bytes(url, config):
    timeout = int(config.get("timeout", 30))
    headers = _headers(referer=config.get("referer", url))

    try:
        response = requests.get(url, headers=headers, timeout=timeout)
        if response.status_code == 200 and response.content:
            return response.content
    except Exception:
        pass

    try:
        from curl_cffi import requests as curl_requests
        response = curl_requests.get(
            url, headers=headers, impersonate="chrome", timeout=timeout
        )
        if response.status_code == 200 and response.content:
            return response.content
    except Exception:
        pass

    return _fetch_image_proxy(url, timeout)


def polite_sleep(config):
    low = float(config.get("delay_min", 1.5))
    high = float(config.get("delay_max", 4.0))
    if high < low:
        high = low
    time.sleep(random.uniform(low, high))
