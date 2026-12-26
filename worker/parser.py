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
# Helpers
# ============================================================
def _na_if_empty(val):
    val = clean_text(val)
    if not val or val.lower() in ("-", "—", "–", "n/a", "na", "ask", "null", "none", "not available"):
        return NOT_AVAILABLE
    return val


def _map_steering(val):
    v = str(val or "").lower()
    if "right" in v or "rhd" in v:
        return "Right Hand"
    if "left" in v or "lhd" in v:
        return "Left Hand"
    return normalize_steering(val)


def _map_drive(val):
    v = str(val or "").lower()
    if "4wd" in v or "4x4" in v or "awd" in v or "all wheel" in v or "4 wheel" in v:
        return "4WD"
    if "2wd" in v or "2 wheel" in v or "two wheel" in v or "fwd" in v:
        return "2WD"
    if "rwd" in v or "rear wheel" in v:
        return "RWD"
    return normalize_drivetrain(val)


def _map_trans(val):
    v = str(val or "").lower()
    if v in ("at", "automatic", "auto"):
        return "Automatic"
    if v in ("mt", "manual"):
        return "Manual"
    if "cvt" in v:
        return "CVT"
    return normalize_transmission(val)


def _map_fuel(val):
    v = str(val or "").lower()
    if "hybrid" in v and "petrol" in v:
        return "Hybrid (Petrol)"
    if "hybrid" in v and "diesel" in v:
        return "Hybrid (Diesel)"
    if "diesel" in v:
        return "Diesel"
    if "petrol" in v or "gasoline" in v:
        return "Petrol"
    if "electric" in v:
        return "Electric"
    return normalize_fuel(val)


def _extract_price_from_text(text, default_currency=NOT_AVAILABLE):
    if not text:
        return NOT_AVAILABLE, default_currency
    # Ask check
    if re.search(r"\bask\b", text, re.I) and not re.search(r"(US\$|JPY|\$|฿)\s*[\d,]+", text):
        return NOT_AVAILABLE, default_currency

    patterns = [
        (r"US\$\s*([\d,]+(?:\.\d+)?)", "USD"),
        (r"USD\s*([\d,]+(?:\.\d+)?)", "USD"),
        (r"JPY\s*([\d,]+(?:\.\d+)?)", "JPY"),
        (r"¥\s*([\d,]+(?:\.\d+)?)", "JPY"),
        (r"THB\s*([\d,]+(?:\.\d+)?)", "THB"),
        (r"฿\s*([\d,]+(?:\.\d+)?)", "THB"),
        (r"\$\s*([\d,]+(?:\.\d+)?)", "USD"),
        (r"([\d,]+(?:\.\d+)?)\s*baht", "THB"),
    ]
    for pat, cur in patterns:
        m = re.search(pat, text, re.I)
        if m:
            return clean_number(m.group(1)), cur

    m = re.search(r"\b([\d,]{4,}(?:\.\d+)?)\b", text)
    if m:
        return clean_number(m.group(1)), default_currency
    return NOT_AVAILABLE, default_currency


# ============================================================
# JSON-LD fallback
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

    year = product.get("productionDate") or product.get("modelDate")
    if year:
        fields["year"] = extract_year(year)

    mileage = product.get("mileageFromOdometer")
    if isinstance(mileage, dict) and mileage.get("value"):
        fields["mileage_km"] = normalize_mileage(mileage.get("value"))
    elif mileage:
        fields["mileage_km"] = normalize_mileage(mileage)

    fields["body_type"] = clean_text(product.get("bodyType")) or None
    fields["colour"] = clean_text(product.get("color")) or None

    engine = product.get("vehicleEngine") or {}
    if isinstance(engine, dict):
        fields["fuel"] = _map_fuel(engine.get("fuelType"))
        disp = engine.get("engineDisplacement")
        if isinstance(disp, dict):
            fields["engine_size_cc"] = normalize_cc(disp.get("value"))
        elif disp:
            fields["engine_size_cc"] = normalize_cc(disp)

    fields["transmission"] = _map_trans(product.get("vehicleTransmission"))
    fields["drivetrain"] = _map_drive(product.get("driveWheelConfiguration"))
    fields["steering"] = _map_steering(product.get("steeringPosition"))

    offers = product.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict) and offers.get("price"):
        fields["fob_price"] = clean_number(offers.get("price"))
        fields["currency"] = clean_text(offers.get("priceCurrency")) or None

    return {k: v for k, v in fields.items() if v not in (None, "", NOT_AVAILABLE)}


# ============================================================
# SITE 1: SBT JAPAN
# ============================================================
def parse_sbt_japan(soup, url):
    text_all = soup.get_text("\n")
    lines = [clean_text(x) for x in text_all.splitlines() if clean_text(x)]

    row = {}
    specs = {}

    # Stock ID
    m = re.search(r"Stock\s*Id\s*[:\-]?\s*([A-Z0-9]+)", text_all, re.I)
    if m:
        row["source_stock_id"] = m.group(1)

    # Inventory location / Country
    m = re.search(r"Inventory\s*location\s*[:\-]?\s*([^\n]+)", text_all, re.I)
    if m:
        loc = clean_text(m.group(1))
        parts = [p.strip() for p in loc.split(",") if p.strip()]
        if parts:
            last = parts[-1]
            if "japan" in last.lower():
                row["country"] = "Japan"
            elif "england" in last.lower() or "uk" in last.lower():
                row["country"] = "United Kingdom"
            elif "singapore" in last.lower():
                row["country"] = "Singapore"
            else:
                row["country"] = last.title()

    # Title
    h1 = soup.find("h1")
    if h1:
        row["title"] = clean_text(h1.get_text(" ", strip=True))

    # Sub-header: e.g. "DAA-ZYX10 2018 SUV" or "0000-EXCAVATOR 2021 Heavy Equipment"
    if not row.get("title"):
        row["title"] = NOT_AVAILABLE

    # Model code, year, body type from subheader
    m = re.search(
        r"\b([A-Z0-9-]+)\s+(20\d{2})\s+([A-Za-z ]+)",
        text_all
    )
    if m:
        specs["model_code"] = m.group(1)
        specs["year"] = m.group(2)
        bt = clean_text(m.group(3))
        if bt and len(bt) < 30:
            specs["body_type"] = bt

    # Price
    price_block = re.search(
        r"Vehicle\s*Price\s*\n?\s*(Ask|JPY\s*[\d,]+)", text_all, re.I
    )
    if price_block:
        pval = price_block.group(1)
        if pval.lower() == "ask":
            row["fob_price"] = NOT_AVAILABLE
            row["currency"] = NOT_AVAILABLE
        else:
            row["fob_price"], row["currency"] = _extract_price_from_text(pval, "JPY")
    else:
        row["fob_price"], row["currency"] = _extract_price_from_text(text_all, "JPY")

    # Icon summary: Mileage, Engine, Transmission, Drive, Steering, Fuel, Door, Seats
    def grab_icon(label, next_labels):
        pat = r"\b" + re.escape(label) + r"\b\s*\n?\s*(.+?)(?=\n|$)"
        mm = re.search(pat, text_all, re.I)
        if not mm:
            return None
        val = clean_text(mm.group(1))
        for nl in next_labels:
            idx = val.lower().find(nl.lower())
            if idx != -1:
                val = val[:idx].strip()
        return val

    labels = ["Mileage", "Engine", "Transmission", "Drive", "Steering", "Fuel", "Door", "Seats"]
    mil = grab_icon("Mileage", labels[1:])
    if mil:
        specs["mileage_km"] = normalize_mileage(mil)

    eng = grab_icon("Engine", labels[2:])
    if eng:
        specs["engine_size_cc"] = normalize_cc(eng)

    tr = grab_icon("Transmission", labels[3:])
    if tr:
        specs["transmission"] = _map_trans(tr)

    dr = grab_icon("Drive", labels[4:])
    if dr:
        specs["drivetrain"] = _map_drive(dr)

    st = grab_icon("Steering", labels[5:])
    if st:
        specs["steering"] = _map_steering(st)

    fu = grab_icon("Fuel", labels[6:])
    if fu:
        specs["fuel"] = _map_fuel(fu)

    drs = grab_icon("Door", labels[7:])
    if drs:
        specs["doors"] = clean_number(drs)

    sts = grab_icon("Seats", labels[7:])
    if sts:
        specs["seats"] = clean_number(sts)

    # Vehicle Details
    vd_match = re.search(
        r"Vehicle Details\s*(.*?)Specifications",
        text_all,
        re.S | re.I,
    )
    if vd_match:
        vd_text = vd_match.group(1)
        pairs = re.findall(
            r"(Make|Model|Body color|Body Type|Doors|Seats)\s*\n\s*([^\n]+)",
            vd_text,
        )
        for k, v in pairs:
            kl = k.lower()
            v = clean_text(v)
            if v.lower() in ("-", ""):
                continue
            if kl == "make":
                row["make"] = v
            elif kl == "model":
                row["model"] = v
            elif kl == "body color":
                specs["colour"] = v
            elif kl == "body type":
                specs["body_type"] = v
            elif kl == "doors":
                specs["doors"] = clean_number(v)
            elif kl == "seats":
                specs["seats"] = clean_number(v)

    # Specifications: Dimension, M3, Vehicle Weight, Gross Vehicle Weight, Max Loading Capacity
    sp_match = re.search(
        r"Specifications\s*(.*?)Car Options",
        text_all,
        re.S | re.I,
    )
    if sp_match:
        sp_text = sp_match.group(1)
        dm = re.search(r"Dimension\s*\n\s*([^\n]+)", sp_text)
        if dm:
            specs["dimension"] = clean_text(dm.group(1))
        m3m = re.search(r"\bM3\s*\n\s*([^\n]+)", sp_text)
        if m3m:
            m3_val = clean_number(m3m.group(1))
            if m3_val:
                specs["dimension"] = (
                    f"{specs['dimension']} (M3: {m3_val})"
                    if specs.get("dimension") else f"M3: {m3_val}"
                )
        wm = re.search(r"Vehicle Weight\s*\n\s*([^\n]+)", sp_text)
        if wm:
            wv = clean_text(wm.group(1))
            if wv != "-kg":
                specs["weight"] = wv

    # Car Options: ONLY active/dark options
    features = []
    seen = set()

    def _is_active_option(el):
        cls = " ".join(el.get("class", [])).lower()
        style = (el.get("style") or "").lower()
        if any(x in cls for x in ("disable", "unavailable", "not-available", "inactive", "off", "grey", "gray")):
            return False
        if "opacity" in style and ("0." in style):
            return False
        if any(x in cls for x in ("active", "available", "selected", "checked", "on")):
            return True
        # Check inside for checkmark/tick
        if el.find(class_=re.compile(r"(check|tick|yes|ok|fa-check)", re.I)):
            return True
        # Text starts with checkmark
        t = el.get_text(" ", strip=True)
        if t.startswith(("✓", "✔", "●")):
            return True
        return False

    # Try structured containers first
    options_block = soup.find(string=re.compile("Car Options", re.I))
    container = None
    if options_block:
        container = options_block.find_parent()
        # go up until we find section containing many li/div options
        for _ in range(4):
            if container and len(container.find_all("li")) >= 5:
                break
            if container:
                container = container.find_parent()

    if container:
        for li in container.find_all(["li", "div"]):
            if li.find(["ul", "ol"]):
                continue
            if _is_active_option(li):
                t = clean_text(li.get_text(" ", strip=True))
                if t and len(t) <= 60 and t.upper() not in UI_FEATURE_WORDS:
                    up = t.upper()
                    if up not in seen:
                        seen.add(up)
                        features.append(up)

    # If DOM class didn't reveal active (some builds use <a> or spans with active class)
    if not features:
        for el in soup.select(
            ".car-options li.active, .car-options li.available, "
            ".options li.active, .options li.available, "
            "li.active, li.available"
        ):
            t = clean_text(el.get_text(" ", strip=True))
            if t and len(t) <= 60 and t.upper() not in UI_FEATURE_WORDS:
                up = t.upper()
                if up not in seen:
                    seen.add(up)
                    features.append(up)

    row["features"] = join_pipe(features[:60])

    # Remarks
    remarks_text = ""
    rm = re.search(r"Remarks\s*\n(.*?)(?:Reviews|SBT offers|$)", text_all, re.S | re.I)
    if rm:
        remarks_text = clean_text(rm.group(1))
        # Filter out discount promo if only promo
        if remarks_text.lower() in ("sbt jpy 1.0k discount", "sbt jpy 2.0k discount"):
            remarks_text = ""
    if remarks_text:
        row["description"] = f"<p>{remarks_text}</p>"
    else:
        row["description"] = NOT_AVAILABLE

    # Meta
    og_title = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(og_title.get("content")) if og_title and og_title.get("content") else row["title"]
    meta_desc = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc.get("content")) if meta_desc and meta_desc.get("content") else NOT_AVAILABLE

    # Images: img.sbtjapan.com/(dealercarphoto|img/carphoto)/<stock_id>/
    stock_id = row.get("source_stock_id")
    image_urls = []
    seen_img = set()
    for img in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original"):
            v = img.get(attr)
            if not v or "img.sbtjapan.com" not in v:
                continue
            if "/html/template/" in v or "signup" in v or "coupon" in v:
                continue
            if stock_id and stock_id.lower() not in v.lower():
                continue
            clean_v = v.split("?")[0]
            if clean_v not in seen_img:
                seen_img.add(clean_v)
                image_urls.append(v)
    for m in re.finditer(r"https?://img\.sbtjapan\.com/(?:dealercarphoto|img/carphoto)/[^\"'\s<>]+", str(soup)):
        u = m.group(0)
        if stock_id and stock_id.lower() not in u.lower():
            continue
        clean_u = u.split("?")[0]
        if clean_u not in seen_img and "/html/template/" not in u.lower():
            seen_img.add(clean_u)
            image_urls.append(u)

    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 2: BE FORWARD
# ============================================================
def parse_beforward(soup, url):
    text_all = soup.get_text("\n")
    row = {}
    specs = {}

    # Stock / Ref No
    m = re.search(r"Stock\s*No\.\s*([A-Z0-9]+)", text_all, re.I)
    if m:
        row["source_stock_id"] = m.group(1)
    else:
        m = re.search(r"Ref\s*No\.\s*([A-Z0-9]+)", text_all, re.I)
        if m:
            row["source_stock_id"] = m.group(1)

    # Title
    h1 = soup.find("h1")
    if h1:
        row["title"] = clean_text(h1.get_text(" ", strip=True))
    else:
        m = re.search(r"BE\s*FORWARD\s*Ref\s*No\.\s*[A-Z0-9]+\s*\n\s*([^\n]+)", text_all)
        row["title"] = clean_text(m.group(1)) if m else NOT_AVAILABLE

    # Price: US$ 56,690 or Ask
    price_m = re.search(r"US\$\s*([\d,]+(?:\.\d+)?)", text_all)
    if price_m:
        row["fob_price"] = clean_number(price_m.group(1))
        row["currency"] = "USD"
    else:
        row["fob_price"] = NOT_AVAILABLE
        row["currency"] = "USD"

    # Specs table: pairs
    def find_pair(label):
        mm = re.search(r"\b" + re.escape(label) + r"\b\s*\n?\s*([^\n]+)", text_all, re.I)
        if mm:
            return clean_text(mm.group(1))
        return None

    mileage = find_pair("Mileage")
    if mileage:
        specs["mileage_km"] = normalize_mileage(mileage)

    year_val = find_pair("Year") or find_pair("Registration Year")
    if year_val:
        specs["year"] = extract_year(year_val)

    engine_val = find_pair("Engine")
    if engine_val:
        specs["engine_size_cc"] = normalize_cc(engine_val)

    fuel_val = find_pair("Fuel")
    if fuel_val:
        specs["fuel"] = _map_fuel(fuel_val)

    loc_val = find_pair("Location")
    if loc_val:
        lv = loc_val.lower()
        if "osaka" in lv or "tokyo" in lv or "nagoya" in lv or "yokohama" in lv or "japan" in lv:
            row["country"] = "Japan"
        elif "united kingdom" in lv or "uk" in lv or "london" in lv:
            row["country"] = "United Kingdom"
        elif "australia" in lv:
            row["country"] = "Australia"
        elif "singapore" in lv:
            row["country"] = "Singapore"
        else:
            row["country"] = loc_val.title()

    steering_val = find_pair("Steering")
    if steering_val:
        specs["steering"] = _map_steering(steering_val)

    color_val = find_pair("Ext. Color") or find_pair("Color")
    if color_val and color_val != "-":
        specs["colour"] = color_val

    drive_val = find_pair("Drive")
    if drive_val:
        specs["drivetrain"] = _map_drive(drive_val)

    trans_val = find_pair("Transmission")
    if trans_val:
        specs["transmission"] = _map_trans(trans_val)

    doors_val = find_pair("Doors")
    if doors_val:
        specs["doors"] = clean_number(doors_val)

    seats_val = find_pair("Seats")
    if seats_val:
        specs["seats"] = clean_number(seats_val)

    chassis_val = find_pair("Chassis") or find_pair("Chassis No.")
    if chassis_val and chassis_val != "-":
        specs["chassis_number"] = clean_text(chassis_val)

    model_code_val = find_pair("Model Code")
    if model_code_val and model_code_val != "-":
        specs["model_code"] = clean_text(model_code_val)

    dim_val = find_pair("Dimension")
    if dim_val:
        specs["dimension"] = clean_text(dim_val)

    # Make / Model from URL or title
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if len(segments) >= 2:
        row["make"] = segments[0].replace("-", " ").title()
        row["model"] = segments[1].replace("-", " ").title()

    # Features: only orange/highlighted active features
    features = []
    seen = set()
    feat_heading = soup.find(string=re.compile(r"^\s*FEATURES\s*$", re.I))
    if feat_heading:
        parent = feat_heading.find_parent()
        # find container with multiple boxes/items
        container = parent
        for _ in range(4):
            if container and len(container.find_all(["div", "span", "li"])) >= 10:
                break
            if container:
                container = container.find_parent()

        if container:
            for el in container.find_all(["div", "span", "li"]):
                if el.find(["div", "ul", "table"]):
                    continue
                t = clean_text(el.get_text(" ", strip=True))
                if not t or len(t) > 45:
                    continue
                if t.upper() in UI_FEATURE_WORDS:
                    continue
                cls = " ".join(el.get("class", [])).lower()
                style = (el.get("style") or "").lower()
                # Orange/highlighted or active class
                is_active = False
                if any(x in cls for x in ("active", "available", "orange", "checked", "on", "selected")):
                    is_active = True
                elif "background" in style and ("orange" in style or "#ff" in style or "#f" in style):
                    is_active = True
                elif "color" in style and ("orange" in style or "#f" in style):
                    is_active = True
                if is_active:
                    up = t.upper()
                    if up not in seen:
                        seen.add(up)
                        features.append(up)

    row["features"] = join_pipe(features[:60])

    # Remarks -> description
    rm = re.search(r"Remarks\s*\n(.*?)(?:STEP\s*1|SHIPPING\s*DESTINATION|$)", text_all, re.S | re.I)
    remarks = ""
    if rm:
        remarks = clean_text(rm.group(1))
        # remove promo "Get discount..." / "FREE QUALITY CHECK"
        remarks = re.sub(r"Get\s+discount.*", "", remarks, flags=re.I).strip()
    if remarks:
        row["description"] = f"<p>{remarks}</p>"
    else:
        row["description"] = NOT_AVAILABLE

    # Meta
    og_title = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(og_title.get("content")) if og_title and og_title.get("content") else row["title"]
    meta_desc = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc.get("content")) if meta_desc and meta_desc.get("content") else NOT_AVAILABLE

    # Images
    stock_id = row.get("source_stock_id")
    image_urls = []
    seen_img = set()
    for m in re.finditer(r"https?://image-cdn\.beforward\.jp/(?:large|small)/[^\"'\s<>]+", str(soup)):
        u = m.group(0)
        u_large = re.sub(r"/small/", "/large/", u, flags=re.I)
        if stock_id and stock_id.lower() not in u_large.lower():
            continue
        if not re.search(r"\.(jpg|jpeg|png)", u_large, re.I):
            continue
        key = u_large.split("?")[0].rsplit("/", 1)[-1]
        if key not in seen_img:
            seen_img.add(key)
            image_urls.append(u_large)

    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 3: JAPAN PARTNER
# ============================================================
def parse_japan_partner(soup, url):
    text_all = soup.get_text("\n")
    row = {}
    specs = {}

    # Stock No
    m = re.search(r"STOCK\s*NO\.?\s*(\d+)", text_all, re.I)
    if m:
        row["source_stock_id"] = m.group(1)

    # Title: h1 or after STOCK NO
    h1 = soup.find("h1")
    if h1:
        row["title"] = clean_text(h1.get_text(" ", strip=True))
    else:
        m = re.search(r"STOCK\s*NO\.?\s*\d+\s*\n\s*([^\n]+)", text_all, re.I)
        row["title"] = clean_text(m.group(1)) if m else NOT_AVAILABLE

    # Price: "Price $ 4,469" (FOB only, not Fob charge / total)
    pm = re.search(r"\bPrice\s*\n?\s*\$\s*([\d,]+(?:\.\d+)?)", text_all, re.I)
    if pm:
        row["fob_price"] = clean_number(pm.group(1))
        row["currency"] = "USD"
    else:
        row["fob_price"] = NOT_AVAILABLE
        row["currency"] = "USD"

    # General Characteristics
    def gp(label):
        mm = re.search(r"\b" + re.escape(label) + r"\b\s*\n?\s*([^\n]+)", text_all, re.I)
        if mm:
            v = clean_text(mm.group(1))
            if v and v.lower() not in ("n/a", "n/a/n/a", "-"):
                return v
        return None

    first_reg = gp("First registration")
    if first_reg:
        specs["year"] = extract_year(first_reg)

    grade = gp("Grade")
    if grade:
        specs["model_code"] = grade

    engine_type = gp("Engine type")
    if engine_type:
        specs["engine_number"] = engine_type

    trans = gp("Transmission")
    if trans:
        specs["transmission"] = _map_trans(trans)

    fuel = gp("Fuel")
    if fuel:
        specs["fuel"] = _map_fuel(fuel)

    cap = gp("Capacity")
    if cap:
        specs["seats"] = clean_number(cap)

    color = gp("Color")
    if color:
        specs["colour"] = color

    chassis = gp("Chassis No")
    if chassis:
        if "*" in chassis:
            specs["chassis_number"] = NOT_AVAILABLE
        else:
            specs["chassis_number"] = chassis

    # Type (right column) overrides model_code if present
    t_type = gp("Type")
    if t_type:
        specs["model_code"] = t_type

    disp = gp("Displacement")
    if disp and disp != "0":
        specs["engine_size_cc"] = normalize_cc(disp)

    drive = gp("Drive")
    if drive:
        specs["drivetrain"] = _map_drive(drive)

    steering = gp("Steering")
    if steering:
        specs["steering"] = _map_steering(steering)

    mileage = gp("Mileage")
    if mileage:
        specs["mileage_km"] = normalize_mileage(mileage)

    vtype = gp("Vehicle Type")
    if vtype:
        specs["body_type"] = vtype

    # Condition -> new_or_used
    cond = gp("Condition")
    if cond:
        row["new_or_used"] = explicit_new_used(cond)

    # Options -> features
    features = []
    seen = set()
    om = re.search(r"OPTIONS\s+OF\s+[^\n]+\s*\n\s*([^\n]+)", text_all, re.I)
    if om:
        opt_line = om.group(1)
        for item in re.split(r"[,|/]", opt_line):
            t = clean_text(item).strip(" .")
            if t and t.upper() not in UI_FEATURE_WORDS:
                up = t.upper()
                if up not in seen:
                    seen.add(up)
                    features.append(up)
    # Special notes
    sn = re.search(r"Special\s*Notes\s*[:\-]\s*([^\n]+)", text_all, re.I)
    if sn:
        for item in re.split(r"[,|]", sn.group(1)):
            t = clean_text(item).strip(" .")
            if t and len(t) > 2 and t.upper() not in seen and t.upper() not in UI_FEATURE_WORDS:
                seen.add(t.upper())
                features.append(t.upper())

    row["features"] = join_pipe(features[:60])

    # Make / Model from URL: /Auto/23780/SAKAI/TS-30/...
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if "Auto" in segments:
        idx = segments.index("Auto")
        if idx + 2 < len(segments):
            row["make"] = segments[idx + 2].title()
        if idx + 3 < len(segments):
            row["model"] = segments[idx + 3].title()

    # Description from meta description (site summary)
    meta_desc = soup.find("meta", attrs={"name": "description"})
    if meta_desc and meta_desc.get("content"):
        row["description"] = f"<p>{clean_text(meta_desc.get('content'))}</p>"
        row["meta_description"] = clean_text(meta_desc.get("content"))
    else:
        row["description"] = NOT_AVAILABLE
        row["meta_description"] = NOT_AVAILABLE

    og_title = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(og_title.get("content")) if og_title and og_title.get("content") else row["title"]

    # Country: Japan Partner is Japanese exporter
    row["country"] = "Japan"

    # Images: main car folder /images/<hash>/
    folder = None
    for img in soup.find_all("img"):
        for attr in ("src", "data-src"):
            v = img.get(attr) or ""
            mm = re.search(r"/images/([a-f0-9]{8,})/", v, re.I)
            if mm and "nissan" not in v.lower() or (mm and not folder):
                # prefer first folder near main image
                if not folder:
                    folder = mm.group(1)
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        mm = re.search(r"/images/([a-f0-9]{8,})/", og_img.get("content"), re.I)
        if mm:
            folder = mm.group(1)

    image_urls = []
    seen_img = set()
    if folder:
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original"):
                v = img.get(attr) or ""
                if f"/images/{folder}/" not in v:
                    continue
                # full size (remove _t)
                u = re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", v, flags=re.I)
                if not u.startswith("http"):
                    u = urljoin("https://www.japan-partner.com", u)
                key = u.split("?")[0]
                if key not in seen_img:
                    seen_img.add(key)
                    image_urls.append(u)
    # Fallback generic image extraction if folder not found
    if not image_urls:
        for img in soup.find_all("img"):
            for attr in ("src", "data-src"):
                v = img.get(attr) or ""
                if "/images/" in v and "recommended" not in v.lower():
                    u = re.sub(r"_t(\.(?:jpg|jpeg|png))$", r"\1", v, flags=re.I)
                    if not u.startswith("http"):
                        u = urljoin("https://www.japan-partner.com", u)
                    key = u.split("?")[0]
                    if key not in seen_img:
                        seen_img.add(key)
                        image_urls.append(u)

    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 4: ONE2CAR / GENERIC
# ============================================================
def parse_one2car(soup, url):
    text_all = soup.get_text("\n")
    row = {}
    specs = {}

    # Stock ID from URL
    m = re.search(r"/(\d{6,})", url)
    if m:
        row["source_stock_id"] = m.group(1)

    h1 = soup.find("h1")
    row["title"] = clean_text(h1.get_text(" ", strip=True)) if h1 else NOT_AVAILABLE

    # Year from title
    ty = extract_year(row["title"])
    if ty:
        specs["year"] = ty

    # Price
    row["fob_price"], row["currency"] = _extract_price_from_text(text_all, "THB")

    # Engine / Transmission / Body from title
    m = re.search(r"(\d\.\d)\s*(?:L)?", row["title"])
    if m:
        specs["engine_size_cc"] = str(int(float(m.group(1)) * 1000))
    if re.search(r"\bMT\b|\bManual\b", row["title"], re.I) or "เกียร์ธรรมดา" in text_all:
        specs["transmission"] = "Manual"
    elif re.search(r"\bAT\b|\bAutomatic\b", row["title"], re.I) or "เกียร์อัตโนมัติ" in text_all:
        specs["transmission"] = "Automatic"

    for bt in ["Pickup", "Truck", "Coupe", "Sedan", "Hatchback", "SUV", "Van", "Wagon"]:
        if re.search(r"\b" + bt + r"\b", row["title"], re.I):
            specs["body_type"] = bt
            break

    # Fuel
    if re.search(r"ดีเซล|diesel", text_all, re.I):
        specs["fuel"] = "Diesel"
    elif re.search(r"เบนซิน|petrol|gasoline", text_all, re.I):
        specs["fuel"] = "Petrol"

    # Mileage from description (Thai: เลขไมล์: 133,213 กม.)
    mm = re.search(r"เลขไมล์\s*:?\s*([\d,]+)", text_all)
    if mm:
        specs["mileage_km"] = clean_number(mm.group(1))

    # Color (สี: ขาว)
    cm = re.search(r"สี\s*:\s*([^\n]+)", text_all)
    if cm:
        val = clean_text(cm.group(1))
        if "ขาว" in val:
            specs["colour"] = "White"
        elif "ดำ" in val:
            specs["colour"] = "Black"
        elif "เทา" in val:
            specs["colour"] = "Grey"
        elif "แดง" in val:
            specs["colour"] = "Red"
        elif "เงิน" in val:
            specs["colour"] = "Silver"

    # Country
    row["country"] = "Thailand"

    # Description
    desc_node = soup.select_one("div[class*='description'], div.detail, .showmore, .content-detail")
    if desc_node:
        html_desc = desc_node.decode_contents()
        # clean links
        dsoup = BeautifulSoup(html_desc, "html.parser")
        for a in dsoup.find_all("a"):
            a.replace_with(a.get_text(" ", strip=True))
        row["description"] = str(dsoup)
    else:
        row["description"] = NOT_AVAILABLE

    og_title = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(og_title.get("content")) if og_title and og_title.get("content") else row["title"]
    meta_desc = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc.get("content")) if meta_desc and meta_desc.get("content") else NOT_AVAILABLE

    # Images: gallery folder
    raw_imgs = []
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        raw_imgs.append(og.get("content"))
    for img in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original"):
            v = img.get(attr)
            if v and "icarcdn.com" in v:
                raw_imgs.append(v)

    folder = None
    for u in raw_imgs:
        m = re.search(r"/(\d+)/gallery_", u)
        if m:
            folder = m.group(1)
            break

    image_urls = []
    seen_img = set()
    for u in raw_imgs:
        if "gallery_" not in u.lower():
            continue
        if folder and f"/{folder}/gallery_" not in u:
            continue
        u2 = re.sub(r"\.webp$", "", u.split("?")[0], flags=re.I)
        if u2 not in seen_img:
            seen_img.add(u2)
            image_urls.append(u2)

    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


def parse_generic(soup, url):
    product = find_vehicle_jsonld(soup)
    jfields = jsonld_fields(product)
    specs = {}
    row = {}

    h1 = soup.find("h1")
    row["title"] = jfields.get("title") or (clean_text(h1.get_text(" ", strip=True)) if h1 else NOT_AVAILABLE)
    row["make"] = jfields.get("make")
    row["model"] = jfields.get("model")

    if jfields.get("year"):
        specs["year"] = jfields["year"]
    if jfields.get("mileage_km"):
        specs["mileage_km"] = jfields["mileage_km"]
    if jfields.get("engine_size_cc"):
        specs["engine_size_cc"] = jfields["engine_size_cc"]
    if jfields.get("transmission"):
        specs["transmission"] = jfields["transmission"]
    if jfields.get("fuel"):
        specs["fuel"] = jfields["fuel"]
    if jfields.get("drivetrain"):
        specs["drivetrain"] = jfields["drivetrain"]
    if jfields.get("steering"):
        specs["steering"] = jfields["steering"]
    if jfields.get("body_type"):
        specs["body_type"] = jfields["body_type"]
    if jfields.get("colour"):
        specs["colour"] = jfields["colour"]

    row["fob_price"] = jfields.get("fob_price", NOT_AVAILABLE)
    row["currency"] = jfields.get("currency", NOT_AVAILABLE)

    # Description
    desc = product.get("description")
    row["description"] = f"<p>{clean_text(desc)}</p>" if desc else NOT_AVAILABLE

    og_title = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(og_title.get("content")) if og_title and og_title.get("content") else row["title"]
    meta_desc = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc.get("content")) if meta_desc and meta_desc.get("content") else NOT_AVAILABLE

    # Images
    image_urls = []
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        image_urls.append(og.get("content"))

    row["image_urls"] = image_urls
    row["specs"] = specs
    return row


# ============================================================
# MASTER BUILDER
# ============================================================
def build_vehicle_row(url, html, config):
    soup = BeautifulSoup(html, "lxml")
    netloc = urlparse(url).netloc.lower()

    if "sbtjapan.com" in netloc:
        parsed = parse_sbt_japan(soup, url)
    elif "beforward.jp" in netloc:
        parsed = parse_beforward(soup, url)
    elif "japan-partner.com" in netloc:
        parsed = parse_japan_partner(soup, url)
    elif "one2car.com" in netloc:
        parsed = parse_one2car(soup, url)
    else:
        parsed = parse_generic(soup, url)

    specs = parsed.get("specs") or {}
    image_urls = parsed.get("image_urls") or []

    title = _na_if_empty(parsed.get("title"))
    make = _na_if_empty(parsed.get("make"))
    model = _na_if_empty(parsed.get("model"))

    # Fallback make/model from URL if missing
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if make == NOT_AVAILABLE and len(segments) >= 2:
        make = segments[0].replace("-", " ").title()
        model = segments[1].replace("-", " ").title()

    # Category logic: pickup -> cars
    combined_for_cat = " ".join([
        title, specs.get("body_type", ""),
        " ".join(str(v) for v in specs.values() if v)
    ])
    if re.search(r"\bpickup\b|\bpick-up\b|กระบะ", combined_for_cat, re.I):
        category = "cars"
    else:
        category = classify_listing_category(combined_for_cat, specs.get("body_type"))

    # new_or_used
    new_or_used = parsed.get("new_or_used")
    if not new_or_used or new_or_used == NOT_AVAILABLE:
        new_or_used = explicit_new_used(title + " " + str(parsed.get("description", "")))

    row = {c: NOT_AVAILABLE for c in CSV_COLUMNS}
    row.update({
        "uml_stock_id": "",
        "stock_owner": "",
        "source_stock_id": _na_if_empty(parsed.get("source_stock_id") or source_stock_id_from_url(url)),
        "source_url": url,
        "new_or_used": new_or_used or NOT_AVAILABLE,
        "listing_category": category,
        "title": title,
        "make": make,
        "model": model,
        "model_code": _na_if_empty(specs.get("model_code")),
        "year": _na_if_empty(specs.get("year")),
        "fob_price": _na_if_empty(parsed.get("fob_price")),
        "currency": _na_if_empty(parsed.get("currency")),
        "mileage_km": _na_if_empty(specs.get("mileage_km")),
        "engine_size_cc": _na_if_empty(specs.get("engine_size_cc")),
        "engine_number": _na_if_empty(specs.get("engine_number")),
        "chassis_number": _na_if_empty(specs.get("chassis_number")),
        "transmission": _na_if_empty(specs.get("transmission")),
        "fuel": _na_if_empty(specs.get("fuel")),
        "drivetrain": _na_if_empty(specs.get("drivetrain")),
        "steering": _na_if_empty(specs.get("steering")),
        "body_type": _na_if_empty(specs.get("body_type")),
        "body_length": _na_if_empty(specs.get("body_length")),
        "dimension": _na_if_empty(specs.get("dimension")),
        "doors": _na_if_empty(specs.get("doors")),
        "seats": _na_if_empty(specs.get("seats")),
        "colour": _na_if_empty(specs.get("colour")),
        "country": _na_if_empty(parsed.get("country")),
        "features": _na_if_empty(parsed.get("features")),
        "description": parsed.get("description") or NOT_AVAILABLE,
        "meta_title": parsed.get("meta_title") or NOT_AVAILABLE,
        "meta_description": parsed.get("meta_description") or NOT_AVAILABLE,
        "image_urls": image_urls,
        "image_files": NOT_AVAILABLE,
    })

    return row, image_urls
