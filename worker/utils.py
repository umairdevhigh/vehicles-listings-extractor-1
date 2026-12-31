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
    text = str(value or "").replace(",", "").lower().strip()
    if not text:
        return None

    # Explicit CC
    match = re.search(r"(\d+(?:\.\d+)?)\s*(cc|cubic|cm3)\b", text)
    if match:
        return str(int(round(float(match.group(1)))))

    # Explicit liters
    match = re.search(r"(\d+(?:\.\d+)?)\s*(l|litre|liter|litres|liters)\b", text)
    if match:
        return str(int(round(float(match.group(1)) * 1000)))

    # Bare number: < 20 → treat as liters (e.g. "1.6" → 1600), else CC
    match = re.search(r"(\d+(?:\.\d+)?)", text)
    if match:
        try:
            val = float(match.group(1))
            if val < 20:
                return str(int(round(val * 1000)))
            return str(int(round(val)))
        except Exception:
            pass

    return None


def normalize_mileage(value):
    text = str(value or "").replace(",", "").lower()
    if not text:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*(km|kms|kilometer|kilometers|miles|mile|mi)?", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit in ("mile", "miles", "mi"):
        number = number * 1.60934
    return str(int(round(number)))


def normalize_steering(value):
    text = str(value or "").lower()
    if not text:
        return None
    if re.search(r"\b(rhd|right hand|right-hand|right drive)\b", text):
        return "Right Hand"
    if re.search(r"\b(lhd|left hand|left-hand|left drive)\b", text):
        return "Left Hand"
    return clean_text(value)


def normalize_transmission(value):
    text = str(value or "").lower().strip()
    if not text:
        return None
    if "cvt" in text:
        return "CVT"
    if re.search(r"\b(at\b|auto|automatic)", text):
        return "Automatic"
    if re.search(r"\b(mt\b|manual)", text):
        return "Manual"
    return clean_text(value)


def normalize_fuel(value):
    text = str(value or "").lower()
    if not text:
        return None
    if "hybrid" in text and "petrol" in text:
        return "Hybrid (Petrol)"
    if "hybrid" in text and "diesel" in text:
        return "Hybrid (Diesel)"
    if "hybrid" in text:
        return "Hybrid"
    if "diesel" in text:
        return "Diesel"
    if "petrol" in text or "gasoline" in text:
        return "Petrol"
    if "electric" in text or re.search(r"\bev\b", text):
        return "Electric"
    if "lpg" in text:
        return "LPG"
    if "cng" in text:
        return "CNG"
    return clean_text(value)


def normalize_drivetrain(value):
    text = str(value or "").lower()
    if not text:
        return None
    for dt in ("4wd", "2wd", "awd", "fwd", "rwd"):
        if re.search(r"\b" + dt + r"\b", text):
            return dt.upper()
    if "four wheel" in text or "all wheel" in text or "4 wheel" in text:
        return "4WD"
    if "two wheel" in text or "front wheel" in text or "2 wheel" in text:
        return "2WD"
    if "rear wheel" in text:
        return "RWD"
    return clean_text(value)


def extract_year(value):
    # "201411" jaisi compact date se bhi 2014 nikal sake
    match = re.search(r"(19[5-9]\d|20[0-2]\d)", str(value or ""))
    return match.group(1) if match else None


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
    if not text:
        return NOT_AVAILABLE
    t = str(text)
    t_strip = t.strip().lower()
    if t_strip in ("used", "new"):
        return t_strip

    # Dealer boilerplate remove (Used Cars Dealer etc.)
    t = re.sub(
        r"(trusted\s+global\s+)?used\s+cars?\s+dealer|used\s+car\s+exporter|"
        r"used\s+cars?\s+for\s+sale|used\s+cars?\s+in\s+japan|"
        r"global\s+used\s+cars?|used\s+cars?\s+exporter|"
        r"sbt\s+is\s+a\s+trusted.*?dealer",
        " ",
        t,
        flags=re.I,
    )

    # Promo phrases jinhe 'new' nahi samajhna
    t = re.sub(r"brand\s+new\s+trim[^.]*", " ", t, flags=re.I)
    t = re.sub(r"brand\s+new\s+car[^.]*", " ", t, flags=re.I)

    # Used markers (priority)
    if re.search(r"\bcondition\s*[:\-]?\s*used\b", t, re.I):
        return "used"
    if re.search(r"\bused\s+(19[5-9]\d|20[0-2]\d)\b", t, re.I):
        return "used"
    if re.search(r"\bused,?\s+for\s+sale\b", t, re.I):
        return "used"
    if re.search(r"มือสอง", t):
        return "used"

    # New markers (strict)
    if re.search(r"\bcondition\s*[:\-]?\s*new\b", t, re.I):
        return "new"
    if re.search(r"\bbrand\s+new\s+vehicle\b|\bnew\s+vehicle\b", t, re.I):
        return "new"
    if re.search(r"^\s*new\b", t, re.I):
        return "new"

    return NOT_AVAILABLE


def classify_listing_category(text, body_type=None):
    combined = f"{text or ''} {body_type or ''}".lower()

    # Explicit machinery evidence must win before passenger-vehicle fallbacks.
    if contains_any(combined, MACHINERY_KEYWORDS):
        return "machinery"

    if contains_any(combined, BUS_KEYWORDS):
        return "buses"

    if contains_any(combined, PICKUP_KEYWORDS):
        return "cars"

    if contains_any(combined, HEAVY_TRUCK_KEYWORDS):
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


def parse_from_description(text):
    """Description me embedded specs se fallback values nikalta hai."""
    out = {}
    if not text:
        return out
    clean = re.sub(r"<[^>]+>", " ", str(text))
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return out

    m = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", clean)
    if m:
        out["year"] = m.group(1)

    m = re.search(r"(\d[\d,]*)\s*km\b", clean, re.I)
    if m:
        out["mileage_km"] = str(int(m.group(1).replace(",", "")))

    if re.search(r"\bMT transmission\b|\bMT\b|manual transmission", clean, re.I):
        out["transmission"] = "Manual"
    elif re.search(r"\bCVT\b", clean, re.I):
        out["transmission"] = "CVT"
    elif re.search(r"\bAT transmission\b|\bAutomatic\b|\bAT\b", clean, re.I):
        out["transmission"] = "Automatic"

    m = re.search(r"\b(4WD|2WD|AWD|FWD|RWD)\b", clean, re.I)
    if m:
        out["drivetrain"] = m.group(1).upper()

    if re.search(r"hybrid\s*\(?petrol\)?", clean, re.I):
        out["fuel"] = "Hybrid (Petrol)"
    elif re.search(r"\bpetrol\b|\bgasoline\b", clean, re.I):
        out["fuel"] = "Petrol"
    elif re.search(r"\bdiesel\b", clean, re.I):
        out["fuel"] = "Diesel"
    elif re.search(r"\belectric\b", clean, re.I):
        out["fuel"] = "Electric"

    if re.search(r"right hand drive|right-hand drive|\bRHD\b", clean, re.I):
        out["steering"] = "Right Hand"
    elif re.search(r"left hand drive|left-hand drive|\bLHD\b", clean, re.I):
        out["steering"] = "Left Hand"

    for body in [
        "SUV", "Sedan", "Coupe", "Hatchback", "Van", "Wagon",
        "Pickup", "Convertible", "Roller", "Excavator", "Bus",
        "Truck", "Coaster",
    ]:
        if re.search(r"\b" + body + r"\b", clean, re.I):
            out["body_type"] = body
            break

    m = re.search(r"Type\s*[-:]\s*([A-Za-z0-9-]+)", clean, re.I)
    if m:
        out["model_code"] = m.group(1)

    m = re.search(r"(\d+)\s*seater", clean, re.I) or re.search(r"(\d+)\s*seats?\b", clean, re.I)
    if m:
        out["seats"] = m.group(1)

    m = re.search(r"(\d+)\s*doors?\b", clean, re.I)
    if m:
        out["doors"] = m.group(1)

    return out
