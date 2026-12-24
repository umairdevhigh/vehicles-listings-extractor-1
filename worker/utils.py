import hashlib
import re
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode, urljoin

from .constants import (
    NOT_AVAILABLE,
    TRACKING_PARAMS,
    MACHINERY_KEYWORDS,
    BUS_KEYWORDS,
    PICKUP_KEYWORDS,
    HEAVY_TRUCK_KEYWORDS,
)


def clean_text(value):
    if value is None:
        return ""
    value = re.sub(r"\s+", " ", str(value)).strip()
    return value


def canonical_url(url):
    url = clean_text(url)
    if not url:
        return url
    parsed = urlparse(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(query),
            "",
        )
    )


def vehicle_code(url):
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:10]


def image_filename(code, index):
    return f"V-{code}_{index:02d}.jpg"


def norm_key(value):
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def clean_number(value):
    if value is None:
        return None
    text = str(value).replace(",", "")
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return None
    number = match.group(0)
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return number


def normalize_cc(value):
    text = str(value or "").lower()
    if not text:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*(l|litre|liter| litres|liters)", text)
    if match:
        return str(int(float(match.group(1)) * 1000))
    match = re.search(r"\d{3,5}", text)
    return match.group(0) if match else None


def normalize_mileage(value):
    text = str(value or "").lower()
    if not text:
        return None
    match = re.search(r"(\d[\d,]*\.?\d*)\s*(km|kms|kilometer|kilometers|miles|mile|mi)?", text)
    if not match:
        return None
    number = float(match.group(1).replace(",", ""))
    unit = (match.group(2) or "").lower()
    if unit in ("mile", "miles", "mi"):
        number = number * 1.60934
    return str(int(round(number)))


def extract_year(value):
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return match.group(0) if match else None


def contains_any(text, terms):
    text = (text or "").lower()
    for term in terms:
        term = term.lower()
        if " " in term or "-" in term:
            if term in text:
                return True
        else:
            if re.search(r"\b" + re.escape(term) + r"\b", text):
                return True
    return False


def explicit_new_used(text):
    """
    Sirf explicit label. Mileage/year se derive NAHI karna.
    """
    text = (text or "").lower()

    if re.search(r"\bused\b", text):
        return "used"
    if re.search(r"\b(brand new|new vehicle|new car|condition\s*[:\-]?\s*new)\b", text):
        return "new"
    return NOT_AVAILABLE


def classify_listing_category(text):
    text = (text or "").lower()

    if contains_any(text, MACHINERY_KEYWORDS):
        return "machinery"

    if contains_any(text, BUS_KEYWORDS):
        return "buses"

    # Pickup pehle, kyunki "pickup truck" me "truck" bhi hota hai
    if contains_any(text, PICKUP_KEYWORDS):
        return "cars"

    if contains_any(text, HEAVY_TRUCK_KEYWORDS):
        return "trucks"

    return "cars"


def source_stock_id_from_url(url):
    path = urlparse(url).path
    patterns = [
        r"/for-sale/.*?/(\d{5,})",
        r"/Auto/(\d+)",
        r"/id/(\d+)",
        r"/used-cars/[^/]+/[^/]+/([A-Za-z0-9-]+)",
        r"/used-[^/]+/[^/]+/([A-Za-z0-9-]+)",
        r"/products/.*?-([a-z0-9]{6,})\.html",
        r"/stocklist/.*?/([A-Za-z0-9-]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, path, re.I)
        if match:
            return match.group(1)
    return None


def join_pipe(values):
    values = [clean_text(v) for v in values if clean_text(v)]
    return "|".join(values) if values else NOT_AVAILABLE


def absolute_url(base, value):
    if not value:
        return None
    return urljoin(base, value.strip())