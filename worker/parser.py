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


# ============================================================
# JSON-LD
# ============================================================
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


def find_vehicle_jsonld(soup):
    for obj in iter_jsonld_objects(soup):
        if is_product_type(obj.get("@type")):
            return obj
    return {}


def dig(data, *keys, default=None):
    cur = data
    for key in keys:
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list) and cur:
            cur = cur[0].get(key) if isinstance(cur[0], dict) else None
        else:
            return default
        if cur is None:
            return default
    return cur


def map_drive(value):
    v = str(value or "").lower()
    if "allwheeldrive" in v or "all wheel" in v or "awd" in v or "4wd" in v:
        return "4WD"
    if "frontwheeldrive" in v or "front wheel" in v or "fwd" in v:
        return "FWD"
    if "rearwheeldrive" in v or "rear wheel" in v or "rwd" in v:
        return "RWD"
    if "twowheeldrive" in v or "two wheel" in v or "2wd" in v:
        return "2WD"
    return normalize_drivetrain(value)


def map_steering(value):
    v = str(value or "").lower()
    if "righthanddriving" in v or "right hand" in v or "right-hand" in v or "rhd" in v:
        return "Right Hand"
    if "lefthanddriving" in v or "left hand" in v or "left-hand" in v or "lhd" in v:
        return "Left Hand"
    return normalize_steering(value)


def jsonld_fields(product):
    fields = {}
    if not isinstance(product, dict) or not product:
        return fields

    fields["title"] = clean_text(product.get("name"))

    brand = product.get("brand")
    if isinstance(brand, dict):
        fields["make"] = clean_text(brand.get("name"))
    elif isinstance(brand, str):
        fields["make"] = clean_text(brand)
    elif isinstance(brand, list) and brand:
        fields["make"] = jsonld_fields({"brand": brand[0]}).get("make")

    model = product.get("model")
    if isinstance(model, dict):
        model = model.get("name")
    fields["model"] = clean_text(model) or None

    year = product.get("productionDate") or product.get("modelDate") or product.get("vehicleModelDate")
    if year:
        fields["year"] = extract_year(year)

    mileage = product.get("mileageFromOdometer")
    if isinstance(mileage, dict):
        val = mileage.get("value")
        unit = str(mileage.get("unitCode") or "").upper()
        if val:
            if unit in ("KMT", "KGM", "KM"):
                fields["mileage_km"] = normalize_mileage(val)
            elif unit in ("SMI", "MI"):
                fields["mileage_km"] = normalize_mileage(f"{val} miles")
            else:
                fields["mileage_km"] = normalize_mileage(val)
    elif mileage:
        fields["mileage_km"] = normalize_mileage(mileage)

    fields["body_type"] = clean_text(product.get("bodyType")) or None

    engine = product.get("vehicleEngine") or {}
    if isinstance(engine, dict):
        fields["fuel"] = normalize_fuel(engine.get("fuelType"))
        fields["engine_number"] = clean_text(engine.get("engineType")) or None
        disp = engine.get("engineDisplacement")
        if isinstance(disp, dict):
            fields["engine_size_cc"] = normalize_cc(disp.get("value"))
        elif disp:
            fields["engine_size_cc"] = normalize_cc(disp)

    fields["colour"] = clean_text(product.get("color")) or None
    fields["transmission"] = normalize_transmission(product.get("vehicleTransmission"))
    fields["drivetrain"] = map_drive(product.get("driveWheelConfiguration"))
    fields["steering"] = map_steering(product.get("steeringPosition"))

    vin = clean_text(product.get("vehicleIdentificationNumber"))
    if vin and "*" not in vin:
        fields["chassis_number"] = vin

    offers = product.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict):
        fields["fob_price"] = clean_number(
            offers.get("price") or offers.get("lowPrice") or offers.get("highPrice")
        )
        fields["currency"] = clean_text(offers.get("priceCurrency")) or None

    images = product.get("image")
    if isinstance(images, str):
        fields["images"] = [images]
    elif isinstance(images, list):
        fields["images"] = [i for i in images if isinstance(i, str)]

    fields["description"] = product.get("description") or None
    fields["source_stock_id"] = clean_text(product.get("sku") or product.get("mpn")) or None

    return {k: v for k, v in fields.items() if v not in (None, "", NOT_AVAILABLE)}


# ============================================================
# Label -> field mapping
# ============================================================
BASE_LABELS = {
    "stockid": "source_stock_id",
    "stockno": "source_stock_id",
    "refno": "source_stock_id",
    "refno.": "source_stock_id",

    "make": "make",
    "brand": "make",
    "model": "model",
    "modelcode": "model_code",
    "type": "model_code",
    "grade": "model_code",
    "verclass": "model_code",

    "year": "year",
    "registrationyear": "year",
    "manufactureyear": "year",
    "firstregistration": "year",

    "mileage": "mileage_km",
    "odometer": "mileage_km",

    "enginesize": "engine_size_cc",
    "enginecapacity": "engine_size_cc",
    "enginecc": "engine_size_cc",
    "displacement": "engine_size_cc",
    "engine": "engine_size_cc",

    "enginenumber": "engine_number",
    "enginetype": "engine_number",

    "chassis": "chassis_number",
    "chassisno": "chassis_number",
    "chassisnumber": "chassis_number",
    "chassis#": "chassis_number",
    "vin": "chassis_number",
    "frame": "chassis_number",
    "frameno": "chassis_number",

    "transmission": "transmission",
    "gearbox": "transmission",

    "fuel": "fuel",
    "fueltype": "fuel",

    "drive": "drivetrain",
    "drivetype": "drivetrain",
    "drivetrain": "drivetrain",
    "drivesystem": "drivetrain",

    "steering": "steering",
    "steeringtype": "steering",   # value validate hoga
    "handdrive": "steering",

    "bodytype": "body_type",
    "body": "body_type",

    "bodylength": "body_length",
    "length": "body_length",
    "dimension": "dimension",
    "dimensions": "dimension",

    "doors": "doors",
    "door": "doors",
    "numberofdoors": "doors",

    "seats": "seats",
    "seat": "seats",
    "seatcapacity": "seats",
    "numberofseats": "seats",
    "seatingcapacity": "seats",

    "colour": "colour",
    "color": "colour",
    "bodycolor": "colour",
    "exteriorcolor": "colour",
    "exteriorcolour": "colour",

    "country": "country",
    "locationcountry": "country",
    "origin": "country",
    "countryoforigin": "country",

    "location": "location",
    "inventorylocation": "location",
    "stockarea": "location",
    "province": "location",
}

SBT_EXTRA = {
    "model": "model_code",          # SBT ka "Model" chassis code hota hai
    "bodycolor": "colour",
    "inventorylocation": "location",
}


def labels_for(netloc):
    labels = dict(BASE_LABELS)
    if "sbtjapan.com" in netloc:
        labels.update(SBT_EXTRA)
    return labels


def _is_label(text, raw_labels):
    t = text.strip().lower()
    for lab in raw_labels:
        if t == lab.lower() or t.startswith(lab.lower() + " ") or t.startswith(lab.lower() + ":"):
            return True
    return False


def _map_spec_value(column, value):
    value = clean_text(value).strip(" :-|")
    if not value:
        return None
    low = value.lower()
    if low in ("-", "—", "–", "n/a", "na", "not available", "ask", "null", "none"):
        return None

    if column == "engine_size_cc":
        return normalize_cc(value)

    if column == "mileage_km":
        return normalize_mileage(value)

    if column == "steering":
        return map_steering(value)

    if column == "transmission":
        return normalize_transmission(value)

    if column == "fuel":
        return normalize_fuel(value)

    if column == "drivetrain":
        return map_drive(value)

    if column == "new_or_used":
        return explicit_new_used(value)

    if column in ("doors", "seats", "body_length"):
        return clean_number(value)

    if column == "dimension":
        return clean_text(value)

    if column == "year":
        return extract_year(value)

    if column == "chassis_number":
        if "*" in value:
            return None
        return clean_text(value)

    if column in ("country", "location", "colour", "body_type", "model_code",
                  "engine_number", "source_stock_id"):
        return clean_text(value)

    return clean_text(value)


def extract_label_values(soup, netloc):
    labels = labels_for(netloc)
    raw_labels = sorted(labels.keys(), key=len, reverse=True)

    lines = [clean_text(x) for x in soup.get_text("\n").splitlines()]
    lines = [x for x in lines if x]

    specs = {}
    skip_next = False

    for idx, line in enumerate(lines):
        if skip_next:
            skip_next = False
            continue

        lower = line.lower()
        matched_label = None

        for raw in raw_labels:
            rl = raw.lower()
            if lower == rl:
                matched_label = raw
                rest = ""
                break
            if lower.startswith(rl + " ") or lower.startswith(rl + ":") or lower.startswith(rl + "-"):
                matched_label = raw
                rest = line[len(raw):].strip(" :：-\t")
                break

        if not matched_label:
            continue

        value = rest
        if not value and idx + 1 < len(lines):
            nxt = lines[idx + 1]
            if not _is_label(nxt, raw_labels):
                value = nxt
                skip_next = True

        if not value or _is_label(value, raw_labels):
            continue

        field = labels.get(matched_label)
        if not field:
            continue

        mapped = _map_spec_value(field, value)
        if mapped and field not in specs:
            specs[field] = mapped

    # Table fallback
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        label = clean_text(cells[0].get_text(" ", strip=True))
        value = clean_text(cells[1].get_text(" ", strip=True))
        key = norm_key(label)
        field = labels.get(key)
        if not field:
            continue
        mapped = _map_spec_value(field, value)
        if mapped and field not in specs:
            specs[field] = mapped

    return specs


# ============================================================
# Title / description / meta
# ============================================================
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
    make = None
    brand = product.get("brand")
    if isinstance(brand, str):
        make = clean_text(brand)
    elif isinstance(brand, dict):
        make = clean_text(brand.get("name"))
    elif isinstance(brand, list) and brand:
        make = extract_make_model({"brand": brand[0]}, title, url)[0]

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


def is_generic_description(desc, netloc):
    low = (desc or "").lower()
    if "sbtjapan.com" in netloc:
        if "sbt is a trusted global used cars dealer" in low:
            return True
        if "certified by 28-points inspection" in low and len(low) < 400:
            return True
    return False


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
    offers = product.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict):
        price = offers.get("price") or offers.get("lowPrice") or offers.get("highPrice")
        currency = offers.get("priceCurrency")
        if price:
            return clean_number(price), clean_text(currency) or NOT_AVAILABLE

    text = soup.get_text(" ", strip=True)
    currency_match = re.search(r"\b(USD|JPY|THB|EUR|GBP|AUD|CAD)\b", text)
    currency = currency_match.group(1) if currency_match else None

    patterns = [
        r"(?:USD|JPY|THB|EUR|GBP|\$|¥|฿)\s*([\d,]+(?:\.\d+)?)",
        r"([\d,]+(?:\.\d+)?)\s*(?:USD|JPY|THB|EUR|GBP)",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, re.I)
        if m:
            return clean_number(m.group(1)), currency or NOT_AVAILABLE

    return NOT_AVAILABLE, currency or NOT_AVAILABLE


def extract_source_stock_id(product, specs, url):
    for key in ("sku", "mpn"):
        val = product.get(key)
        if val:
            return clean_text(val)
    if specs.get("source_stock_id"):
        return specs["source_stock_id"]
    from_url = source_stock_id_from_url(url)
    return from_url or NOT_AVAILABLE


# ============================================================
# Features
# ============================================================
def add_feature(features, seen, text):
    text = clean_text(text).strip(" -|•·✓✔●")
    if not text or len(text) > 80:
        return
    up = text.upper()
    if up in UI_FEATURE_WORDS or up in seen:
        return
    if re.search(r"^(home|about|contact|faq|privacy|terms|copyright|all rights)", up):
        return
    seen.add(up)
    features.append(up)


def is_active_li(li):
    cls = " ".join(li.get("class", [])).lower()
    if re.search(r"\b(active|checked|selected|enabled|standard|equipped|installed|yes|on)\b", cls):
        return True
    if li.find(class_=re.compile(r"(check|tick|yes|ok|fa-check)", re.I)):
        return True
    if li.find("input", attrs={"checked": True}):
        return True
    text = li.get_text(" ", strip=True)
    return text.startswith(("✓", "✔", "●"))


def extract_features(soup, url, specs, desc_plain):
    netloc = urlparse(url).netloc.lower()
    features = []
    seen = set()

    # Japan Partner: Special Notes
    if "japan-partner.com" in netloc:
        text = soup.get_text(" ", strip=True)
        m = re.search(r"Special Notes\s*:?\s*(.*?)(?:\s*##|\s*general characteristics|$)", text, re.I)
        if m:
            for item in re.split(r"[,|]", m.group(1)):
                add_feature(features, seen, item)
        if features:
            return join_pipe(features)
        return NOT_AVAILABLE

    # SBT: only active/checked options
    if "sbtjapan.com" in netloc:
        candidates = []
        for container in soup.select("[class*='option'], [class*='feature'], [class*='equip']"):
            for li in container.find_all("li"):
                candidates.append(li)

        # "Car Options" heading ke parent ke li
        for heading in soup.find_all(string=re.compile("Car Options", re.I)):
            parent = heading.find_parent()
            if parent:
                for li in parent.find_all("li"):
                    candidates.append(li)

        for li in candidates:
            if is_active_li(li):
                add_feature(features, seen, li.get_text(" ", strip=True))

        return join_pipe(features[:60]) if features else NOT_AVAILABLE

    # BE Forward: STANDARD FEATURES
    if "beforward.jp" in netloc:
        lines = [clean_text(x) for x in soup.get_text("\n").splitlines()]
        collecting = False
        for line in lines:
            low = line.lower()
            if "standard features" in low or "equipment" in low:
                collecting = True
                continue
            if collecting:
                if re.match(r"^(specs|accessories|remarks|description|similar|recommended)", low):
                    break
                if len(line) <= 70 and not re.search(r"^(ref no|location|chassis|engine size|fuel|drive|seats|transmission|doors|steering|dimension|registration year|m3)", low):
                    add_feature(features, seen, line)
        if features:
            return join_pipe(features[:60])

    # Generic active only (wrong "all options" se bachne ke liye)
    for li in soup.select("[class*='feature'] li.active, [class*='option'] li.active, [class*='equipment'] li.active, li.checked, li.selected"):
        add_feature(features, seen, li.get_text(" ", strip=True))

    return join_pipe(features[:60]) if features else NOT_AVAILABLE


# ============================================================
# Images
# ============================================================
def _is_bad_image(url):
    low = url.lower()
    if any(w in low for w in BAD_IMAGE_WORDS):
        return True
    if low.endswith(".svg"):
        return True
    return False


def extract_image_urls(soup, base_url, stock_id=None, max_images=30):
    netloc = urlparse(base_url).netloc.lower()
    candidates = []

    def add(url, key_fn=None):
        if not url:
            return
        if url.startswith("//"):
            url = "https:" + url
        full = absolute_url(base_url, url)
        if not full or not full.startswith("http"):
            return
        if _is_bad_image(full):
            return
        key = key_fn(full) if key_fn else full.split("?")[0]
        if any(k == key for k, _ in candidates):
            return
        candidates.append((key, full))

    # ---------- one2car ----------
    if "one2car.com" in netloc:
        raw = []
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            raw.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                v = img.get(attr)
                if v and "icarcdn.com" in v:
                    raw.append(v)
        for a in soup.find_all("a", href=True):
            if "icarcdn.com" in a["href"]:
                raw.append(a["href"])

        # gallery folder detect
        folder = None
        for u in raw:
            m = re.search(r"/(\d+)/gallery_", u)
            if m:
                folder = m.group(1)
                break

        def one2car_key(u):
            base = u.split("?")[0]
            base = re.sub(r"\.webp$", "", base, flags=re.I)
            return base

        for u in raw:
            low = u.lower()
            if "gallery_" not in low:
                continue
            if folder and f"/{folder}/gallery_" not in u:
                continue
            if "main-s_" in low or "profile_pic" in low or "qr-code" in low:
                continue
            u2 = re.sub(r"\.webp$", "", u, flags=re.I)
            add(u2, one2car_key)

        return [u for _, u in candidates[:max_images]]

    # ---------- BE Forward ----------
    if "beforward.jp" in netloc:
        raw = []
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            raw.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original"):
                v = img.get(attr)
                if v and "image-cdn.beforward.jp" in v:
                    raw.append(v)
        for m in re.finditer(r"https?://image-cdn\.beforward\.jp/[^\"'\s<>]+", str(soup)):
            raw.append(m.group(0))

        def bf_key(u):
            base = re.sub(r"/small/", "/large/", u.split("?")[0], flags=re.I)
            return base.rsplit("/", 1)[-1]

        for u in raw:
            u2 = re.sub(r"/small/", "/large/", u, flags=re.I)
            if "image-cdn.beforward.jp/large/" not in u2.lower():
                continue
            if stock_id and stock_id.lower() not in u2.lower():
                continue
            add(u2, bf_key)

        return [u for _, u in candidates[:max_images]]

    # ---------- SBT ----------
    if "sbtjapan.com" in netloc:
        raw = []
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            raw.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original"):
                v = img.get(attr)
                if v and "img.sbtjapan.com" in v:
                    raw.append(v)
        for m in re.finditer(r"https?://img\.sbtjapan\.com/[^\"'\s<>]+", str(soup)):
            raw.append(m.group(0))

        def sbt_key(u):
            return u.split("?")[0]

        for u in raw:
            low = u.lower()
            if "/html/template/" in low or "signup_coupon" in low:
                continue
            if not re.search(r"img\.sbtjapan\.com/(img/carphoto|dealercarphoto)/", low):
                continue
            if stock_id and stock_id.lower() not in low:
                continue
            add(u, sbt_key)

        return [u for _, u in candidates[:max_images]]

    # ---------- Japan Partner ----------
    if "japan-partner.com" in netloc:
        og = soup.find("meta", property="og:image")
        folder = None
        if og and og.get("content"):
            m = re.search(r"/images/([a-f0-9]{8,})/", og.get("content"), re.I)
            if m:
                folder = m.group(1)

        raw = []
        if og and og.get("content"):
            raw.append(og.get("content"))
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-zoom-image"):
                v = img.get(attr)
                if v and "/images/" in v:
                    raw.append(v)
        for a in soup.find_all("a", href=True):
            if "/images/" in a["href"]:
                raw.append(a["href"])

        def jp_key(u):
            base = u.split("?")[0]
            return re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", base, flags=re.I)

        for u in raw:
            if folder and f"/images/{folder}/" not in u:
                continue
            u2 = re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", u, flags=re.I)
            add(u2, jp_key)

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

    for a in soup.find_all("a", href=True):
        if re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", a["href"], re.I):
            add(a["href"])

    return [u for _, u in candidates[:max_images]]


# ============================================================
# Category / country / URL discovery
# ============================================================
def body_type_from_title(title):
    for t in ["Pickup", "Truck", "Coupe", "Sedan", "Hatchback", "SUV", "Van",
              "Wagon", "Convertible", "Roller", "Excavator", "Bus", "Coaster",
              "Tractor", "Forklift", "Loader", "Grader", "Dozer"]:
        if re.search(r"\b" + re.escape(t) + r"\b", title or "", re.I):
            return t
    return None


def country_from_location(location):
    if not location:
        return None
    parts = [p.strip() for p in re.split(r"[,/]", location) if p.strip()]
    if not parts:
        return None
    last = parts[-1]
    if len(last) <= 25 and not re.search(r"\d", last):
        return last.title()
    return None


def country_from_text(text, netloc):
    low = (text or "").lower()
    if "one2car.com" in netloc:
        if "thailand" in low or "ประเทศไทย" in text:
            return "Thailand"
    if "japan-partner.com" in netloc:
        if "for import from japan" in low or "japan partner" in low:
            return "Japan"
    for name, pattern in [
        ("Japan", r"\bjapan\b"),
        ("Thailand", r"\bthailand\b"),
        ("UAE", r"\buae\b|united arab emirates"),
        ("Singapore", r"\bsingapore\b"),
        ("United Kingdom", r"\bunited kingdom\b|\buk\b"),
        ("Korea", r"\bkorea\b"),
    ]:
        if re.search(pattern, low):
            return name
    return None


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


# ============================================================
# Main row builder
# ============================================================
def build_vehicle_row(url, html, config):
    soup = BeautifulSoup(html, "lxml")
    netloc = urlparse(url).netloc.lower()

    product = find_vehicle_jsonld(soup)
    jsonld = jsonld_fields(product)
    label_specs = extract_label_values(soup, netloc)

    specs = {}
    # JSON-LD priority, label fallback
    for src in (jsonld, label_specs):
        for k, v in src.items():
            if v in (None, "", NOT_AVAILABLE):
                continue
            if k not in specs or specs[k] in (None, "", NOT_AVAILABLE):
                specs[k] = v

    title = extract_title(soup, product)
    make, model = extract_make_model(product, title, url)

    raw_desc = extract_description_raw(soup, product)
    description = clean_description_html(raw_desc)
    if description != NOT_AVAILABLE and is_generic_description(description, netloc):
        description = NOT_AVAILABLE

    desc_plain = (
        BeautifulSoup(description, "lxml").get_text(" ", strip=True)
        if description != NOT_AVAILABLE else ""
    )

    # Description fallback
    desc_fallback = parse_from_description(desc_plain)
    for k, v in desc_fallback.items():
        if k not in specs and v:
            specs[k] = v

    # Title fallback
    if "year" not in specs:
        ty = extract_year(title)
        if ty:
            specs["year"] = ty

    if "engine_size_cc" not in specs:
        m = re.search(r"(\d+(?:\.\d+)?)\s*L\b", title, re.I)
        if m:
            specs["engine_size_cc"] = str(int(round(float(m.group(1)) * 1000)))

    # Normalize
    if specs.get("transmission"):
        specs["transmission"] = normalize_transmission(specs["transmission"]) or specs["transmission"]
    if specs.get("fuel"):
        specs["fuel"] = normalize_fuel(specs["fuel"]) or specs["fuel"]
    if specs.get("steering"):
        specs["steering"] = map_steering(specs["steering"]) or specs["steering"]
    if specs.get("drivetrain"):
        specs["drivetrain"] = map_drive(specs["drivetrain"]) or specs["drivetrain"]

    # Body type: title better in some cases (one2car pickup)
    title_body = body_type_from_title(title)
    if title_body:
        specs["body_type"] = title_body

    # Country
    country = specs.get("country")
    if not country and specs.get("location"):
        country = country_from_location(specs["location"])
    if not country:
        country = country_from_text(soup.get_text(" ", strip=True), netloc)

    # new_or_used: BUG FIX — Not Available ko truthy na maano
    new_or_used = specs.get("new_or_used")
    if not new_or_used or new_or_used == NOT_AVAILABLE:
        new_or_used = explicit_new_used(title + " " + desc_plain)
    if (not new_or_used or new_or_used == NOT_AVAILABLE) and ("มือสอง" in (title + " " + desc_plain)):
        new_or_used = "used"

    features = extract_features(soup, url, specs, desc_plain)

    combined = " ".join([
        title,
        desc_plain,
        " ".join(str(v) for v in specs.values() if v),
        features if features != NOT_AVAILABLE else "",
    ])

    # Pickup -> cars (Thai กระบะ included)
    if re.search(r"\bpickup\b|\bpick-up\b|กระบะ", combined, re.I):
        category = "cars"
    else:
        category = classify_listing_category(combined, specs.get("body_type"))

    image_urls = extract_image_urls(
        soup, url, stock_id=specs.get("source_stock_id"), max_images=int(config.get("max_images", 30))
    )

    # model_code from chassis prefix only for japan-partner
    if not specs.get("model_code") and "japan-partner.com" in netloc:
        chassis = specs.get("chassis_number")
        if chassis and "-" in chassis:
            prefix = chassis.split("-")[0].strip()
            if prefix and len(prefix) <= 12:
                specs["model_code"] = prefix

    row = {column: NOT_AVAILABLE for column in CSV_COLUMNS}
    row.update({
        "uml_stock_id": "",
        "stock_owner": "",
        "source_stock_id": extract_source_stock_id(product, specs, url),
        "source_url": url,
        "new_or_used": new_or_used or NOT_AVAILABLE,
        "listing_category": category,
        "title": title,
        "make": make,
        "model": model,
        "model_code": specs.get("model_code", NOT_AVAILABLE),
        "year": specs.get("year", NOT_AVAILABLE),
        "fob_price": specs.get("fob_price", NOT_AVAILABLE),
        "currency": specs.get("currency", NOT_AVAILABLE),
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
        "country": country or NOT_AVAILABLE,
        "features": features,
        "description": description,
        "meta_title": extract_meta_title(soup),
        "meta_description": extract_meta_description(soup),
        "image_urls": NOT_AVAILABLE,
        "image_files": NOT_AVAILABLE,
    })

    # price fallback
    if row["fob_price"] == NOT_AVAILABLE:
        price, currency = extract_price(soup, product)
        row["fob_price"] = price
        row["currency"] = currency

    row = apply_ai_if_enabled(row, config)
    return row, image_urls
