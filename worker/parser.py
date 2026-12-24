import json
import os
import re
from urllib.parse import urlparse, urljoin

from bs4 import BeautifulSoup

from .constants import (
    NOT_AVAILABLE,
    CSV_COLUMNS,
    BAD_IMAGE_WORDS,
)
from .utils import (
    clean_text,
    norm_key,
    clean_number,
    normalize_cc,
    normalize_mileage,
    extract_year,
    explicit_new_used,
    classify_listing_category,
    source_stock_id_from_url,
    join_pipe,
    absolute_url,
)
from .ai import generate_ai_content

PRODUCT_TYPES = {"Product", "Car", "Vehicle", "Automobile", "MotorVehicle"}


def is_product_type(value):
    if isinstance(value, str):
        return value in PRODUCT_TYPES
    if isinstance(value, list):
        return any(v in PRODUCT_TYPES for v in value)
    return False


def iter_jsonld_objects(soup):
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                if "@graph" in item:
                    stack.extend(item["@graph"])
                yield item


def find_product_jsonld(soup):
    for obj in iter_jsonld_objects(soup):
        if is_product_type(obj.get("@type")):
            return obj
    return {}


def dig(data, *keys, default=None):
    current = data
    for key in keys:
        if isinstance(current, dict):
            current = current.get(key)
        elif isinstance(current, list) and current:
            current = current[0].get(key) if isinstance(current[0], dict) else None
        else:
            return default
        if current is None:
            return default
    return current


def extract_offers(product):
    offers = product.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict):
        price = offers.get("price") or offers.get("lowPrice") or offers.get("highPrice")
        currency = offers.get("priceCurrency")
        return clean_number(price), clean_text(currency) or None
    return None, None


def extract_title(soup, product):
    title = product.get("name")
    if not title:
        itemprop = soup.find(attrs={"itemprop": "name"})
        if itemprop:
            title = itemprop.get_text(" ", strip=True)
    if not title and soup.find("h1"):
        title = soup.find("h1").get_text(" ", strip=True)
    if not title:
        og = soup.find("meta", property="og:title")
        if og:
            title = og.get("content")
    if not title and soup.find("title"):
        title = soup.find("title").get_text(" ", strip=True)
    return clean_text(title) or NOT_AVAILABLE


def extract_brand(product):
    brand = product.get("brand")
    if isinstance(brand, str):
        return clean_text(brand)
    if isinstance(brand, dict):
        return clean_text(brand.get("name"))
    if isinstance(brand, list) and brand:
        return extract_brand({"brand": brand[0]})
    return None


def make_model_from_url(url):
    path = urlparse(url).path
    segments = [s for s in path.strip("/").split("/") if s]

    if "for-sale" in segments:
        idx = segments.index("for-sale")
        if idx + 1 < len(segments):
            parts = segments[idx + 1].split("-")
            if len(parts) >= 2:
                return parts[0].title(), parts[1].title()

    if "products" in segments:
        idx = segments.index("products")
        if idx + 1 < len(segments):
            parts = segments[idx + 1].split("-")
            if len(parts) >= 2:
                return parts[0].title(), parts[1].title()

    if "Auto" in segments:
        idx = segments.index("Auto")
        if idx + 3 < len(segments):
            return segments[idx + 2].title(), segments[idx + 3].title()

    if "used-cars" in segments:
        idx = segments.index("used-cars")
        if idx + 2 < len(segments):
            return segments[idx + 1].title(), segments[idx + 2].title()

    if "used-" in path:
        for i, seg in enumerate(segments):
            if seg.startswith("used-") and i + 1 < len(segments):
                make = seg.replace("used-", "").title()
                model = segments[i + 1].replace("-", " ").title()
                return make, model

    if "beforward.jp" in urlparse(url).netloc and len(segments) >= 2:
        return segments[0].title(), segments[1].title()

    return None, None


def extract_make_model(product, title, url):
    make = extract_brand(product)
    model = product.get("model")
    if isinstance(model, dict):
        model = model.get("name")
    model = clean_text(model) or None

    if not make or not model:
        url_make, url_model = make_model_from_url(url)
        make = make or url_make
        model = model or url_model

    return make or NOT_AVAILABLE, model or NOT_AVAILABLE


def extract_description_raw(soup, product):
    desc = product.get("description")
    if desc:
        return str(desc)

    itemprop = soup.find(attrs={"itemprop": "description"})
    if itemprop:
        return itemprop.get_text(" ", strip=True)

    selectors = [
        "div.woocommerce-product-details__short-description",
        "div.product-description",
        "div.description",
        "div#description",
        "section.description",
        "div[class*='description']",
    ]
    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            return node.decode_contents()

    meta = soup.find("meta", attrs={"name": "description"})
    if meta:
        return meta.get("content") or ""

    og = soup.find("meta", property="og:description")
    return og.get("content") if og else ""


def clean_description_html(raw):
    if not raw:
        return NOT_AVAILABLE

    soup = BeautifulSoup(str(raw), "html.parser")

    for tag in soup.find_all(["script", "style", "iframe", "img", "noscript", "svg"]):
        tag.decompose()

    # Hyperlink hatao, anchor text rakho
    for anchor in soup.find_all("a"):
        anchor.replace_with(anchor.get_text(" ", strip=True))

    allowed = {
        "p", "h1", "h2", "h3", "h4", "h5", "h6",
        "ul", "ol", "li", "strong", "b", "em", "i", "br",
        "table", "thead", "tbody", "tr", "th", "td", "blockquote",
    }

    for tag in soup.find_all(True):
        if tag.name not in allowed:
            tag.unwrap()
        else:
            tag.attrs = {}

    if not soup.find(True):
        text = soup.get_text(" ", strip=True)
        return f"<p>{text}</p>" if text else NOT_AVAILABLE

    html = "".join(str(child) for child in soup.contents).strip()
    return html or NOT_AVAILABLE


SPEC_ALIASES = {
    "modelcode": "model_code",
    "enginesize": "engine_size_cc",
    "enginenumber": "engine_number",
    "chassisnumber": "chassis_number",
    "bodytype": "body_type",
    "bodylength": "body_length",
    "dimension": "dimension",
    "drivetrain": "drivetrain",
    "mileage": "mileage_km",
    "steering": "steering",
    "steeringtype": "steering",
    "fuel": "fuel",
    "fueltype": "fuel",
    "numberofdoors": "doors",
    "doors": "doors",
    "numberofseats": "seats",
    "seats": "seats",
    "colour": "colour",
    "color": "colour",
    "transmission": "transmission",
    "year": "year",
    "country": "country",
}


def _map_spec_value(column, value):
    value = clean_text(value)
    if not value:
        return None
    if column == "engine_size_cc":
        return normalize_cc(value)
    if column == "mileage_km":
        return normalize_mileage(value)
    if column in ("doors", "seats", "body_length", "dimension"):
        return clean_number(value)
    if column == "year":
        return extract_year(value)
    return value


def extract_specs(soup):
    specs = {}
    raw = {}

    def add(label, value):
        key = norm_key(label)
        column = SPEC_ALIASES.get(key)
        if not column:
            return
        value = _map_spec_value(column, value)
        if value and column not in specs:
            specs[column] = value

    # table rows
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            label = cells[0].get_text(" ", strip=True)
            value = cells[1].get_text(" ", strip=True)
            add(label, value)

    # dl dt/dd
    for dl in soup.find_all("dl"):
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            add(dt.get_text(" ", strip=True), dd.get_text(" ", strip=True))

    # li Key: Value
    for li in soup.find_all("li"):
        text = li.get_text(" ", strip=True)
        if ":" in text and len(text) < 160:
            label, value = text.split(":", 1)
            add(label, value)

    return specs


def extract_features(soup):
    features = []
    seen = set()

    containers = soup.find_all(
        ["ul", "div", "section"],
        class_=re.compile(r"feature|equipment|accessor|option", re.I),
    )

    for container in containers:
        for li in container.find_all("li"):
            text = clean_text(li.get_text(" ", strip=True))
            if not text or len(text) > 90:
                continue
            key = text.upper()
            if key not in seen:
                seen.add(key)
                features.append(key)

    return join_pipe(features)


def extract_meta_title(soup):
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return clean_text(og.get("content"))
    if soup.title:
        return clean_text(soup.title.get_text(" ", strip=True))
    return NOT_AVAILABLE


def extract_meta_description(soup):
    meta = soup.find("meta", attrs={"name": "description"})
    if meta and meta.get("content"):
        return clean_text(meta.get("content"))
    og = soup.find("meta", property="og:description")
    if og and og.get("content"):
        return clean_text(og.get("content"))
    return NOT_AVAILABLE


def extract_price(soup, product):
    price, currency = extract_offers(product)
    if price:
        return price, currency or NOT_AVAILABLE

    text = soup.get_text(" ", strip=True)

    currency_match = re.search(r"\b(USD|JPY|THB|EUR|GBP|AUD|CAD)\b", text)
    currency = currency_match.group(1) if currency_match else None

    patterns = [
        r"(?:USD|JPY|THB|EUR|GBP|\$|¥|฿)\s*([\d,]+(?:\.\d+)?)",
        r"([\d,]+(?:\.\d+)?)\s*(?:USD|JPY|THB|EUR|GBP)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return clean_number(match.group(1)), currency or NOT_AVAILABLE

    return NOT_AVAILABLE, currency or NOT_AVAILABLE


def extract_source_stock_id(product, url):
    for key in ("sku", "mpn"):
        value = product.get(key)
        if value:
            return clean_text(value)
    from_url = source_stock_id_from_url(url)
    return from_url or NOT_AVAILABLE


def extract_image_urls(soup, base_url, max_images=30):
    candidates = []

    def add(value):
        if not value:
            return
        full = absolute_url(base_url, value)
        if not full or not full.startswith("http"):
            return
        low = full.lower()
        if any(word in low for word in BAD_IMAGE_WORDS):
            return
        if low.endswith(".svg"):
            return
        if full not in candidates:
            candidates.append(full)

    for meta in soup.find_all("meta", property="og:image"):
        add(meta.get("content"))

    for img in soup.find_all("img"):
        for attr in ("data-src", "data-lazy-src", "data-original", "data-zoom-image", "src"):
            add(img.get(attr))

        srcset = img.get("srcset") or img.get("data-srcset")
        if srcset:
            parts = [p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()]
            if parts:
                add(parts[-1])

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        if re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", href, re.I):
            add(href)

    return candidates[:max_images]


def looks_like_vehicle_url(url):
    path = urlparse(url).path
    patterns = [
        r"/for-sale/.*?/\d{5,}",
        r"/products/.*?\.html",
        r"/Auto/\d+/",
        r"/id/\d+/",
        r"/used-[^/]+/[^/]+/[A-Za-z0-9-]+/?$",
        r"/used-cars/[^/]+/[^/]+/[A-Za-z0-9-]+/?$",
        r"/[A-Z]{2,}\d{3,}/?$",
    ]
    return any(re.search(p, path, re.I) for p in patterns)


def discover_vehicle_links(soup, base_url):
    domain = urlparse(base_url).netloc.lower()
    links = []
    for anchor in soup.find_all("a", href=True):
        full = urljoin(base_url, anchor["href"])
        if urlparse(full).netloc.lower() != domain:
            continue
        if not looks_like_vehicle_url(full):
            continue
        if full not in links:
            links.append(full)
    return links


def apply_ai_if_enabled(row, config):
    if config.get("content_mode") != "ai":
        return row

    api_key = config.get("gemini_api_key") or os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        return row

    try:
        ai = generate_ai_content(
            title=row.get("title"),
            description=row.get("description"),
            api_key=api_key,
            model=config.get("gemini_model", "gemini-2.5-flash"),
        )
        if not ai:
            return row
        row["meta_title"] = ai.get("meta_title") or row["meta_title"]
        row["meta_description"] = ai.get("meta_description") or row["meta_description"]
        if ai.get("description"):
            row["description"] = clean_description_html(ai["description"])
    except Exception:
        pass
    return row


def build_vehicle_row(url, html, config):
    soup = BeautifulSoup(html, "lxml")
    product = find_product_jsonld(soup)

    title = extract_title(soup, product)
    make, model = extract_make_model(product, title, url)
    price, currency = extract_price(soup, product)
    specs = extract_specs(soup)
    features = extract_features(soup)
    raw_desc = extract_description_raw(soup, product)
    description = clean_description_html(raw_desc)
    meta_title = extract_meta_title(soup)
    meta_description = extract_meta_description(soup)
    stock_id = extract_source_stock_id(product, url)
    image_urls = extract_image_urls(soup, url, max_images=int(config.get("max_images", 30)))

    combined = " ".join(
        [
            title,
            description if description != NOT_AVAILABLE else "",
            " ".join(specs.values()),
            features if features != NOT_AVAILABLE else "",
        ]
    )

    new_or_used = explicit_new_used(title + " " + description)
    category = classify_listing_category(combined)

    row = {column: NOT_AVAILABLE for column in CSV_COLUMNS}
    row.update(
        {
            "uml_stock_id": "",
            "stock_owner": "",
            "source_stock_id": stock_id or NOT_AVAILABLE,
            "source_url": url,
            "new_or_used": new_or_used,
            "listing_category": category,
            "title": title,
            "make": make,
            "model": model,
            "model_code": specs.get("model_code", NOT_AVAILABLE),
            "year": specs.get("year", NOT_AVAILABLE),
            "fob_price": price or NOT_AVAILABLE,
            "currency": currency or NOT_AVAILABLE,
            "mileage_km": specs.get("mileage_km", NOT_AVAILABLE),
            "engine_size_cc": specs.get("engine_size_cc", NOT_AVAILABLE),
            "engine_number": specs.get("engine_number", NOT_AVAILABLE),
            "chassis_number": specs.get("chassis_number", NOT_AVAILABLE),
            "transmission": specs.get("transmission", NOT_AVAILABLE),
            "fuel": specs.get("fuel", NOT_AVAILABLE),
            "drivetrain": specs.get("drivetrain", NOT_AVAILABLE),
            "steering": specs.get("steering", NOT_AVAILABLE),
            "body_type": specs.get("body_type", NOT_AVAILABLE),
            "body_length": specs.get("body_length", NOT_AVAILABLE),
            "dimension": specs.get("dimension", NOT_AVAILABLE),
            "doors": specs.get("doors", NOT_AVAILABLE),
            "seats": specs.get("seats", NOT_AVAILABLE),
            "colour": specs.get("colour", NOT_AVAILABLE),
            "country": specs.get("country", NOT_AVAILABLE),
            "features": features,
            "description": description,
            "meta_title": meta_title,
            "meta_description": meta_description,
            "image_urls": NOT_AVAILABLE,
            "image_files": NOT_AVAILABLE,
        }
    )

    row = apply_ai_if_enabled(row, config)
    return row, image_urls