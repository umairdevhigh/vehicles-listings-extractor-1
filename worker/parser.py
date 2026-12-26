import json
import os
import re
from urllib.parse import urlparse, urljoin

from bs4 import BeautifulSoup

from .constants import (
    NOT_AVAILABLE,
    CSV_COLUMNS,
    BAD_IMAGE_WORDS,
    UI_FEATURE_WORDS,
)
from .utils import (
    clean_text,
    norm_key,
    clean_number,
    normalize_cc,
    normalize_mileage,
    normalize_steering,
    normalize_transmission,
    normalize_fuel,
    normalize_drivetrain,
    extract_year,
    explicit_new_used,
    classify_listing_category,
    source_stock_id_from_url,
    join_pipe,
    absolute_url,
    parse_from_description,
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

    if any(s.startswith("used-") for s in segments):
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


def extract_description_raw(soup, product, url):
    netloc = urlparse(url).netloc.lower()

    # SBT: meta/JSON-LD vehicle desc better than generic inspection text
    if "sbtjapan.com" in netloc:
        if product.get("description"):
            return str(product["description"])
        meta = soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            return meta.get("content")
        for sel in [".remarks", ".car-description", ".description-box"]:
            node = soup.select_one(sel)
            if node:
                return node.decode_contents()

    desc = product.get("description")
    if desc:
        return str(desc)

    itemprop = soup.find(attrs={"itemprop": "description"})
    if itemprop:
        return itemprop.get_text(" ", strip=True)

    selectors = [
        "div.woocommerce-product-details__short-description",
        "div.product-description",
        "div#description",
        "section.description",
        "div.car-details-description",
        "div.remarks",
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
    "chassis": "chassis_number",
    "chassisnumber": "chassis_number",
    "frame": "chassis_number",
    "frameno": "chassis_number",
    "vin": "chassis_number",
    "enginesize": "engine_size_cc",
    "enginecapacity": "engine_size_cc",
    "enginecc": "engine_size_cc",
    "displacement": "engine_size_cc",
    "engine": "engine_size_cc",
    "enginenumber": "engine_number",
    "bodytype": "body_type",
    "body": "body_type",
    "bodylength": "body_length",
    "length": "body_length",
    "dimension": "dimension",
    "dimensions": "dimension",
    "drivetrain": "drivetrain",
    "drive": "drivetrain",
    "drivesystem": "drivetrain",
    "drivetype": "drivetrain",
    "mileage": "mileage_km",
    "odometer": "mileage_km",
    "steering": "steering",
    "steeringtype": "steering",
    "handdrive": "steering",
    "fuel": "fuel",
    "fueltype": "fuel",
    "numberofdoors": "doors",
    "doors": "doors",
    "door": "doors",
    "numberofseats": "seats",
    "seats": "seats",
    "seat": "seats",
    "seatingcapacity": "seats",
    "colour": "colour",
    "color": "colour",
    "exteriorcolor": "colour",
    "exteriorcolour": "colour",
    "transmission": "transmission",
    "gearbox": "transmission",
    "year": "year",
    "manufactureyear": "year",
    "modelyear": "year",
    "registrationyear": "year",
    "country": "country",
    "origin": "country",
    "countryoforigin": "country",
    "location": "country",
    "condition": "new_or_used",
}


def _map_spec_value(column, value):
    value = clean_text(value)
    if not value or value in ("-", "N/A", "n/a", "—", "–"):
        return None
    if column == "engine_size_cc":
        return normalize_cc(value)
    if column == "mileage_km":
        return normalize_mileage(value)
    if column == "steering":
        return normalize_steering(value)
    if column == "transmission":
        return normalize_transmission(value)
    if column == "fuel":
        return normalize_fuel(value)
    if column == "drivetrain":
        return normalize_drivetrain(value)
    if column == "new_or_used":
        return explicit_new_used(value)
    if column in ("doors", "seats", "body_length", "dimension"):
        return clean_number(value)
    if column == "year":
        return extract_year(value)
    return value


def extract_specs(soup):
    specs = {}

    def add(label, value):
        key = norm_key(label)
        column = SPEC_ALIASES.get(key)

        if key == "type":
            v = clean_text(value)
            if re.search(r"[A-Za-z].*\d|\d.*[A-Za-z]", v) and len(v) <= 15 and " " not in v:
                column = "model_code"
            else:
                column = "body_type"

        if not column:
            return
        mapped = _map_spec_value(column, value)
        if mapped and column not in specs:
            specs[column] = mapped

    # 1) table tr
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            add(cells[0].get_text(" ", strip=True), cells[1].get_text(" ", strip=True))

    # 2) dl
    for dl in soup.find_all("dl"):
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            add(dt.get_text(" ", strip=True), dd.get_text(" ", strip=True))

    # 3) li Key: Value
    for li in soup.find_all("li"):
        text = li.get_text(" ", strip=True)
        if ":" in text and len(text) < 160:
            label, value = text.split(":", 1)
            add(label, value)

    # 4) li/div two-child label+value (BE Forward style)
    for li in soup.find_all(["li", "div"]):
        children = [
            c for c in li.find_all(recursive=False)
            if c.name in ("span", "div", "strong", "b", "p", "dt", "dd")
        ]
        if len(children) == 2:
            label = children[0].get_text(" ", strip=True)
            value = children[1].get_text(" ", strip=True)
            if label and value and len(label) < 50 and len(value) < 100:
                add(label, value)

    return specs


def extract_features(soup, url):
    netloc = urlparse(url).netloc.lower()
    features = []
    seen = set()

    def add_feature(text):
        text = clean_text(text).strip(" -|•·✓✔●")
        if not text or len(text) > 70:
            return
        up = text.upper()
        if up in UI_FEATURE_WORDS or up in seen:
            return
        if re.search(r"^(home|about|contact|faq|privacy|terms|copyright|all rights)", up):
            return
        seen.add(up)
        features.append(up)

    # SBT: only active/checked items
    if "sbtjapan.com" in netloc:
        for sel in [
            "li.active", "li.checked", "li.selected",
            ".feature.active", ".equipment.active", ".accessor.active",
            ".features-list li.active", ".equipment-list li.active",
            "li:has(> i.fa-check)", "li:has(> span.check)",
        ]:
            try:
                for el in soup.select(sel):
                    add_feature(el.get_text(" ", strip=True))
            except Exception:
                pass

        if not features:
            for li in soup.select("li"):
                cls = " ".join(li.get("class", [])).lower()
                if re.search(r"\b(active|checked|selected|yes|true)\b", cls):
                    add_feature(li.get_text(" ", strip=True))
                elif li.find(class_=re.compile(r"(check|tick|yes|fa-check|ok)\b", re.I)):
                    add_feature(li.get_text(" ", strip=True))
        return join_pipe(features[:60])

    # Generic: active first
    for el in soup.select(
        "[class*='feature'] [class*='active'], "
        "[class*='equipment'] [class*='active'], "
        "li.active, li.checked"
    ):
        add_feature(el.get_text(" ", strip=True))

    if not features:
        containers = soup.find_all(
            ["ul", "div", "section"],
            class_=re.compile(r"feature|equipment|accessor|option|amenities", re.I),
        )
        for c in containers:
            lis = c.find_all("li")
            # Huge checklist bina active marker ke skip
            if len(lis) > 35:
                continue
            for li in lis:
                cls = " ".join(li.get("class", [])).lower()
                if re.search(r"\b(disabled|no|off|not-available|unavailable)\b", cls):
                    continue
                if li.find(class_=re.compile(r"(disabled|cross|times|remove|close)\b", re.I)):
                    continue
                add_feature(li.get_text(" ", strip=True))

    # Table-based features (Yes/✓)
    if not features:
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                k = cells[0].get_text(" ", strip=True)
                v = cells[1].get_text(" ", strip=True)
                if re.search(r"feature|equipment|accessor|option", k, re.I) and v:
                    for item in re.split(r"[,|/]", v):
                        add_feature(item)
                elif v.strip().lower() in ("yes", "✓", "✔", "available", "standard", "o") and len(k) < 40:
                    add_feature(k)

    return join_pipe(features[:60])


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


def _is_bad_image_url(full_url, netloc):
    low = full_url.lower()
    if any(word in low for word in BAD_IMAGE_WORDS):
        return True
    if low.endswith((".svg", ".gif")):
        return True
    if netloc in ("sbtjapan.com", "www.sbtjapan.com", "beforward.jp", "www.beforward.jp", "japan-partner.com", "www.japan-partner.com"):
        if low.endswith(".webp"):
            return True
    # extension check (tracking pixels often no ext)
    if not re.search(r"\.(jpg|jpeg|png|webp|bmp)(\?|$)", low):
        return True
    return False


def extract_image_urls(soup, base_url, stock_id=None, max_images=30):
    netloc = urlparse(base_url).netloc.lower()
    candidates = []

    def add(value, key_fn=None):
        if not value:
            return
        if value.startswith("//"):
            value = "https:" + value
        full = absolute_url(base_url, value)
        if not full or not full.startswith("http"):
            return
        if _is_bad_image_url(full, netloc):
            return
        key = key_fn(full) if key_fn else full.split("?")[0]
        if not key:
            return
        if any(k == key for k, _ in candidates):
            return
        candidates.append((key, full))

    # ---------- Site specific ----------
    if "japan-partner.com" in netloc:
        # find hash folder from og:image or first /images/<hash>/
        hash_folder = None
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            m = re.search(r"/images/([a-f0-9]{8,})/", og.get("content"), re.I)
            if m:
                hash_folder = m.group(1)
        if not hash_folder:
            for img in soup.find_all("img"):
                for attr in ("src", "data-src", "data-original"):
                    v = img.get(attr)
                    if v:
                        m = re.search(r"/images/([a-f0-9]{8,})/", v, re.I)
                        if m:
                            hash_folder = m.group(1)
                            break
                if hash_folder:
                    break

        if hash_folder:
            folder_pat = f"/images/{hash_folder}/"
            raw_urls = []
            if og and og.get("content"):
                raw_urls.append(og.get("content"))
            for img in soup.find_all("img"):
                for attr in ("src", "data-src", "data-original", "data-zoom-image"):
                    v = img.get(attr)
                    if v and folder_pat in v:
                        raw_urls.append(v)
            for a in soup.find_all("a", href=True):
                if folder_pat in a["href"]:
                    raw_urls.append(a["href"])

            def jp_key(full):
                # strip _t thumb to get full-size key
                base = full.split("?")[0]
                base = re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", base, flags=re.I)
                return base

            for u in raw_urls:
                # prefer full size: remove _t before extension
                u_full = re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", u, flags=re.I)
                add(u_full, jp_key)

        # if hash filter found none, fallback generic below
        if candidates:
            return [u for _, u in candidates[:max_images]]

    if "beforward.jp" in netloc:
        pat = re.compile(r"https?://image-cdn\.beforward\.jp/(?:large|small)/[^\"'\s<>]+", re.I)
        # collect from attributes + raw html
        raw_urls = []
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            raw_urls.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                v = img.get(attr)
                if v and "image-cdn.beforward.jp" in v:
                    raw_urls.append(v)
        for m in pat.finditer(str(soup)):
            raw_urls.append(m.group(0))

        def bf_key(full):
            base = full.split("?")[0]
            # normalize /small/ to /large/ and dedupe by filename after stock id
            base_large = re.sub(r"/small/", "/large/", base, flags=re.I)
            filename = base_large.rsplit("/", 1)[-1]
            return filename

        for u in raw_urls:
            u_large = re.sub(r"/small/", "/large/", u, flags=re.I)
            if stock_id and stock_id.lower() not in u_large.lower():
                # keep only if stock id matches or generic large
                if "image-cdn.beforward.jp/large/" not in u_large.lower():
                    continue
                # if stock_id known but not in url, skip
                if stock_id and re.match(r"^[A-Z]{2}\d+", stock_id, re.I) and stock_id.lower() not in u_large.lower():
                    continue
            add(u_large, bf_key)

        if candidates:
            return [u for _, u in candidates[:max_images]]

    if "sbtjapan.com" in netloc:
        raw_urls = []
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            raw_urls.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                v = img.get(attr)
                if v and "img.sbtjapan.com" in v:
                    raw_urls.append(v)
        for m in re.finditer(r"https?://img\.sbtjapan\.com/[^\"'\s<>]+", str(soup)):
            raw_urls.append(m.group(0))

        def sbt_key(full):
            return full.split("?")[0]

        for u in raw_urls:
            low = u.lower()
            if "/html/template/" in low or "signup_coupon" in low:
                continue
            if not re.search(r"img\.sbtjapan\.com/(img/carphoto|dealercarphoto)/", low):
                continue
            if stock_id and stock_id.lower() not in low:
                continue
            add(u, sbt_key)

        if candidates:
            return [u for _, u in candidates[:max_images]]

    # ---------- Generic ----------
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        add(og.get("content"))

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

    return [u for _, u in candidates[:max_images]]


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
    netloc = urlparse(url).netloc.lower()

    title = extract_title(soup, product)
    make, model = extract_make_model(product, title, url)
    price, currency = extract_price(soup, product)
    specs = extract_specs(soup)
    stock_id = extract_source_stock_id(product, url)
    raw_desc = extract_description_raw(soup, product, url)
    description = clean_description_html(raw_desc)
    meta_title = extract_meta_title(soup)
    meta_description = extract_meta_description(soup)
    features = extract_features(soup, url)
    image_urls = extract_image_urls(
        soup, url, stock_id=stock_id, max_images=int(config.get("max_images", 30))
    )

    # Description fallback specs
    desc_plain = BeautifulSoup(description, "lxml").get_text(" ", strip=True) if description != NOT_AVAILABLE else ""
    desc_fallback = parse_from_description(desc_plain)
    for k, v in desc_fallback.items():
        if k not in specs and v:
            specs[k] = v

    # Title fallback year + engine
    if "year" not in specs:
        ty = extract_year(title)
        if ty:
            specs["year"] = ty
    if "engine_size_cc" not in specs:
        m = re.search(r"(\d+(?:\.\d+)?)\s*L\b", title, re.I)
        if m:
            specs["engine_size_cc"] = str(int(round(float(m.group(1)) * 1000)))

    # Normalize values
    if specs.get("transmission"):
        specs["transmission"] = normalize_transmission(specs["transmission"]) or specs["transmission"]
    if specs.get("fuel"):
        specs["fuel"] = normalize_fuel(specs["fuel"]) or specs["fuel"]
    if specs.get("steering"):
        specs["steering"] = normalize_steering(specs["steering"]) or specs["steering"]
    if specs.get("drivetrain"):
        specs["drivetrain"] = normalize_drivetrain(specs["drivetrain"]) or specs["drivetrain"]

    # Country: explicit on page only
    if "country" not in specs:
        page_text = soup.get_text(" ", strip=True)
        if re.search(r"\b(?:country|location|origin)\s*[:\-]?\s*japan\b", page_text, re.I) or \
           re.search(r"\b(?:from|in)\s+japan\b", desc_plain, re.I) or \
           ("japanese used car" in page_text.lower()):
            specs["country"] = "Japan"

    # new_or_used
    new_or_used = specs.get("new_or_used") or explicit_new_used(title + " " + desc_plain)
    if new_or_used == NOT_AVAILABLE:
        # title prefixes like "Used 2015"
        if re.search(r"^\s*used\b", title, re.I) or re.search(r"\bused\s+(19|20)\d{2}\b", desc_plain, re.I):
            new_or_used = "used"
        elif re.search(r"^\s*new\b|\bbrand new\b", title, re.I):
            new_or_used = "new"

    combined = " ".join(
        [
            title,
            desc_plain,
            " ".join(specs.values()),
            features if features != NOT_AVAILABLE else "",
        ]
    )
    category = classify_listing_category(combined, specs.get("body_type"))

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
