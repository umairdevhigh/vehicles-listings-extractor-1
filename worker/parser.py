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
)
from .ai import generate_ai_content

PRODUCT_TYPES = {"Product", "Car", "Vehicle", "Automobile", "MotorVehicle"}
JAFTIM_BAD_IMAGES = ("_thumb", "recapatach", "qualitycontrol", "fastshipping")


# ============================================================
# Helpers
# ============================================================
def visible_text(soup):
    clone = BeautifulSoup(str(soup), "lxml")
    for tag in clone(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return clone.get_text("\n")


def clean_visible_soup(soup):
    clone = BeautifulSoup(str(soup), "lxml")
    for tag in clone(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return clone


def _na_if_empty(val):
    val = clean_text(val)
    if not val or val.lower() in (
        "-", "—", "–", "n/a", "na", "ask", "null", "none", "not available",
        "unknown", "n/a/na", "not specified", "#", ":", "no", "no.",
    ):
        return NOT_AVAILABLE
    return val


def _pretty_category(cat):
    if not cat or cat == NOT_AVAILABLE:
        return NOT_AVAILABLE
    return str(cat).strip().title()


def _pretty_condition(cond):
    if not cond or cond == NOT_AVAILABLE:
        return NOT_AVAILABLE
    c = str(cond).strip().lower()
    if c in ("used", "new"):
        return c.title()
    return NOT_AVAILABLE


def _text_to_html(text):
    if not text:
        return NOT_AVAILABLE
    s = str(text).strip()
    if not s:
        return NOT_AVAILABLE
    if "<p>" in s or "<br" in s or "<div" in s:
        return s
    paragraphs = [p.strip() for p in re.split(r"\n+", s) if p.strip()]
    if not paragraphs:
        return NOT_AVAILABLE
    return "".join(f"<p>{p}</p>" for p in paragraphs)


def _extract_operating_hours(text, is_machinery=False):
    if not text:
        return None
    m = re.search(r"\b(?:Hour\s*Meter|Operating\s*Hours?|Hours?)\s*[:\-]?\s*([\d,]+)", str(text), re.I)
    if m:
        return clean_number(m.group(1))
    m = re.search(r"([\d,]+)\s*(?:hrs?|hours?)\b", str(text), re.I)
    if m:
        return clean_number(m.group(1))
    if is_machinery:
        m = re.search(r"\(([\d,]+)\s*ml\.?\)", str(text), re.I)
        if m:
            return clean_number(m.group(1))
    return None


def _dedupe_images(urls):
    seen = set()
    out = []
    for u in urls:
        if not u or not isinstance(u, str):
            continue
        low = u.lower()
        if any(w in low for w in BAD_IMAGE_WORDS):
            continue
        key = u.split("?")[0].split("#")[0]
        if key in seen:
            continue
        seen.add(key)
        out.append(u)
    return out[:30]


def _is_valid_stock_id(val):
    if not val:
        return False
    v = clean_text(val)
    if not v or len(v) < 4:
        return False
    low = v.lower()
    if low in ("hello", "hi", "signin", "sign in", "login", "register",
               "search", "home", "contact", "menu", "close", "welcome", "guest"):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-_]{3,}", v))


def _is_reasonable_price(val):
    if not val:
        return False
    try:
        n = float(str(val).replace(",", ""))
        return 50 <= n <= 100000000
    except Exception:
        return False


def _pretty_brand(value):
    key = clean_text(value).lower().replace("_", " ")
    mapping = {
        "toyota": "Toyota", "honda": "Honda", "nissan": "Nissan",
        "suzuki": "Suzuki", "isuzu": "Isuzu", "ford": "Ford",
        "mercedes-benz": "Mercedes-Benz", "mercedes benz": "Mercedes-Benz",
        "hyundai": "Hyundai", "volvo": "Volvo", "kubota": "Kubota",
        "jcb": "JCB", "sakai": "Sakai", "man": "MAN",
        "mitsubishi": "Mitsubishi", "mazda": "Mazda", "bmw": "BMW",
        "scania": "Scania", "hino": "Hino", "bobcat": "Bobcat",
        "land rover": "Land Rover", "land-rover": "Land Rover",
        "li auto": "Li Auto", "li-auto": "Li Auto",
        "formula leopard": "Formula Leopard", "formula-leopard": "Formula Leopard",
    }
    return mapping.get(key, clean_text(value).title())


def _pretty_model(value):
    slug = clean_text(value).lower().replace("_", "-")
    mapping = {
        "c-hr": "C-HR", "4runner": "4Runner", "santa-fe": "Santa Fe",
        "step-wgn": "Step WGN", "vellfire": "Vellfire", "c-class": "C-Class",
        "jcb-others": "JCB Others", "kubota-others": "Kubota Others",
        "volvo-others": "Volvo Others", "excavator": "Excavator",
        "d-max": "D-MAX", "glc300": "GLC300", "ranger": "Ranger",
        "carry": "Carry", "hilux": "Hilux", "fortuner": "Fortuner",
        "coaster": "Coaster", "pajero": "Pajero", "x1": "X1", "l6": "L6",
        "titanium-7": "Titanium 7", "skyline": "Skyline", "aqua": "Aqua",
        "ractis": "Ractis", "probox": "Probox", "ts-30": "TS-30",
        "kx015-4": "KX015-4", "r440": "R440", "discovery-4": "Discovery 4",
        "tgx-26-500": "TGX 26.500", "mu-x": "MU-X",
    }
    if slug in mapping:
        return mapping[slug]
    if re.search(r"\d", slug):
        return clean_text(value).upper()
    return clean_text(value).title()


def _map_steering(val):
    v = str(val or "").lower()
    if re.search(r"\b(right|rhd|right hand|right-hand)\b", v):
        return "Right Hand"
    if re.search(r"\b(left|lhd|left hand|left-hand)\b", v):
        return "Left Hand"
    res = normalize_steering(val)
    if res and res.lower() in ("right", "left"):
        return "Right Hand" if res.lower() == "right" else "Left Hand"
    return res if res and res.lower() in ("right hand", "left hand") else NOT_AVAILABLE


def _map_drive(val):
    v = str(val or "").lower()
    if re.search(r"4wd|4x4|awd|all wheel|four wheel|4 wheel", v):
        return "4WD"
    if re.search(r"2wd|2 wheel|two wheel|front wheel|fwd", v):
        return "2WD"
    if re.search(r"rwd|rear wheel", v):
        return "RWD"
    res = normalize_drivetrain(val)
    return res if res in ("4WD", "2WD", "RWD", "FWD") else NOT_AVAILABLE


def _map_trans(val):
    v = str(val or "").lower().strip()
    if v in ("at", "automatic", "auto"):
        return "Automatic"
    if v in ("mt", "manual"):
        return "Manual"
    if "cvt" in v:
        return "CVT"
    res = normalize_transmission(val)
    return res if res in ("Automatic", "Manual", "CVT") else NOT_AVAILABLE


def _map_fuel(val):
    v = str(val or "").lower()
    if not v:
        return NOT_AVAILABLE
    if "hybrid" in v and "petrol" in v:
        return "Hybrid (Petrol)"
    if "hybrid" in v and "diesel" in v:
        return "Hybrid (Diesel)"
    if "hybrid" in v:
        return "Hybrid"
    if "diesel" in v:
        return "Diesel"
    if "petrol" in v or "gasoline" in v:
        return "Petrol"
    if "electric" in v or re.search(r"\bev\b", v):
        return "Electric"
    if "lpg" in v:
        return "LPG"
    if "cng" in v:
        return "CNG"
    return NOT_AVAILABLE


def _clean_colour(val):
    val = clean_text(val)
    if not val or val.lower() in ("-", "n/a", "unknown", "not available", "no.", "no"):
        return NOT_AVAILABLE
    low = val.lower()
    mapping = {
        "black": "Black", "white": "White", "silver": "Silver",
        "grey": "Grey", "gray": "Grey", "pearl": "Pearl",
        "purple": "Purple", "blue": "Blue", "red": "Red",
        "yellow": "Yellow", "orange": "Orange", "green": "Green",
        "brown": "Brown", "bronze": "Bronze", "gold": "Gold",
        "beige": "Beige", "maroon": "Maroon",
    }
    for k, v in mapping.items():
        if k in low:
            return v
    return val.title()


def _map_condition_url(url_or_text):
    if not url_or_text:
        return None
    v = str(url_or_text).lower()
    if "usedcondition" in v or "used condition" in v:
        return "Used"
    if "newcondition" in v or "new condition" in v:
        return "New"
    return None


def _extract_price_from_text(text, default_currency=NOT_AVAILABLE):
    if not text:
        return NOT_AVAILABLE, default_currency
    if re.search(r"\bask\b", text, re.I) and not re.search(r"(US\$|JPY|\$|฿|THB|USD)\s*[\d,]+", text):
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
        (r"([\d,]+(?:\.\d+)?)\s*บาท", "THB"),
    ]
    for pat, cur in patterns:
        m = re.search(pat, text, re.I)
        if m:
            val = clean_number(m.group(1))
            if _is_reasonable_price(val):
                return val, cur
    return NOT_AVAILABLE, default_currency


def parse_lines_pairs(lines, labels):
    label_map = {}
    for l in labels:
        k = l.lower().strip()
        label_map[k] = l
        label_map[k.rstrip("#.").strip()] = l

    labels_sorted = sorted(labels, key=len, reverse=True)
    pairs = {}
    i = 0
    n = len(lines)

    def is_label_line(text):
        low = clean_text(text).lower().strip()
        core = low.rstrip("#.").strip()
        if low in label_map or core in label_map:
            return True
        for l in labels_sorted:
            ll = l.lower()
            if low == ll or low.startswith(ll + " ") or low.startswith(ll + ":") or low.startswith(ll + "#"):
                return True
            if ll.endswith("#") and low.startswith(ll):
                return True
        return False

    while i < n:
        raw_line = clean_text(lines[i])
        if not raw_line:
            i += 1
            continue
        low = raw_line.lower().strip()
        core = low.rstrip("#.").strip()
        matched = None
        value = ""
        if low in label_map:
            matched = label_map[low]
        elif core in label_map:
            matched = label_map[core]
        else:
            for l in labels_sorted:
                ll = l.lower()
                if low == ll:
                    matched = l
                    break
                if low.startswith(ll + ":") or low.startswith(ll + " ") or low.startswith(ll + "#"):
                    matched = l
                    value = raw_line[len(l):].strip(" :-#\t")
                    break
                if ll.endswith("#") and low.startswith(ll):
                    matched = l
                    value = raw_line[len(l):].strip(" :-#\t")
                    break
        if matched:
            if not value or value in ("#", "-", ":", ""):
                if i + 1 < n:
                    nxt = clean_text(lines[i + 1])
                    if nxt and not is_label_line(nxt):
                        value = nxt
                        i += 1
            value = value.strip(" :-#\t")
            if matched not in pairs and value:
                pairs[matched] = clean_text(value)
        i += 1
    return pairs


def extract_table_pairs_from_soup(soup):
    clone = clean_visible_soup(soup)
    pairs = {}
    for tr in clone.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            label = clean_text(cells[0].get_text(" ", strip=True)).rstrip(":")
            value = clean_text(cells[1].get_text(" ", strip=True))
            if label and value and label.lower() not in pairs:
                pairs[label.lower()] = value
    for li in clone.find_all("li"):
        text = clean_text(li.get_text(" ", strip=True))
        if ":" in text and len(text) < 180:
            l, v = text.split(":", 1)
            l = clean_text(l).lower()
            if l and l not in pairs:
                pairs[l] = clean_text(v)
    return pairs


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


def jsonld_fields(product):
    fields = {}
    if not isinstance(product, dict) or not product:
        return fields
    fields["title"] = clean_text(product.get("name"))
    brand = product.get("brand")
    if isinstance(brand, dict):
        fields["make"] = _pretty_brand(brand.get("name"))
    elif isinstance(brand, str):
        fields["make"] = _pretty_brand(brand)
    elif isinstance(brand, list) and brand:
        fields["make"] = jsonld_fields({"brand": brand[0]}).get("make")
    model = product.get("model")
    if isinstance(model, dict):
        model = model.get("name")
    fields["model"] = _pretty_model(model) if model else None
    year = product.get("productionDate") or product.get("modelDate") or product.get("vehicleModelDate")
    if year:
        fields["year"] = extract_year(year)
    mileage = product.get("mileageFromOdometer")
    if isinstance(mileage, dict) and mileage.get("value"):
        unit = str(mileage.get("unitCode") or "").upper()
        val = mileage.get("value")
        if unit in ("SMI", "MI"):
            fields["mileage_km"] = normalize_mileage(f"{val} miles")
        else:
            fields["mileage_km"] = normalize_mileage(val)
    elif mileage:
        fields["mileage_km"] = normalize_mileage(mileage)
    fields["body_type"] = clean_text(product.get("bodyType")) or None
    fields["colour"] = _clean_colour(product.get("color")) if product.get("color") else None
    if product.get("fuelType"):
        fields["fuel"] = _map_fuel(product.get("fuelType"))
    engine = product.get("vehicleEngine") or {}
    if isinstance(engine, dict):
        if not fields.get("fuel") and engine.get("fuelType"):
            fields["fuel"] = _map_fuel(engine.get("fuelType"))
        disp = engine.get("engineDisplacement")
        if isinstance(disp, dict):
            fields["engine_size_cc"] = normalize_cc(disp.get("value"))
        elif disp:
            fields["engine_size_cc"] = normalize_cc(disp)
        if engine.get("engineType"):
            fields["engine_number"] = clean_text(engine["engineType"]) or None
    fields["transmission"] = _map_trans(product.get("vehicleTransmission"))
    fields["drivetrain"] = _map_drive(product.get("driveWheelConfiguration"))
    fields["steering"] = _map_steering(product.get("steeringPosition"))
    if product.get("seatingCapacity"):
        fields["seats"] = str(product["seatingCapacity"])
    if product.get("numberOfDoors"):
        fields["doors"] = str(product["numberOfDoors"])
    if product.get("vehicleIdentificationNumber"):
        vin = clean_text(product["vehicleIdentificationNumber"])
        if vin and "*" not in vin:
            fields["chassis_number"] = vin
    if product.get("itemCondition"):
        cond = _map_condition_url(product["itemCondition"])
        if cond:
            fields["condition"] = cond
    offers = product.get("offers")
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if isinstance(offers, dict):
        p = offers.get("price") or offers.get("lowPrice") or offers.get("highPrice")
        if p:
            val = clean_number(p)
            if _is_reasonable_price(val):
                fields["fob_price"] = val
                fields["currency"] = clean_text(offers.get("priceCurrency")) or None
    for key in ("sku", "mpn"):
        if product.get(key):
            fields["source_stock_id"] = clean_text(product[key])
            break
    if product.get("description"):
        fields["description_raw"] = str(product["description"])
    return {k: v for k, v in fields.items() if v not in (None, "", NOT_AVAILABLE)}


# ============================================================
# SITE 1: SBT JAPAN
# ============================================================
def parse_sbt_japan(soup, url):
    text_all = visible_text(soup)
    row = {"specs": {}}
    specs = row["specs"]
    path_lower = urlparse(url).path.lower()
    if "/used-cars/" in path_lower or "/used-cars" in path_lower:
        row["condition"] = "used"
    elif "/new-cars/" in path_lower:
        row["condition"] = "new"
    m = re.search(r"Stock\s*Id\s*[:\-]?\s*([A-Z0-9]+)", text_all, re.I)
    if not m:
        m = re.search(r"/used-cars/[^/]+/[^/]+/([A-Za-z0-9-]+)", urlparse(url).path)
    if m:
        row["source_stock_id"] = m.group(1)
    h1 = soup.find("h1")
    title = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    ogt = soup.find("meta", property="og:title")
    og_title = clean_text(ogt.get("content")) if ogt and ogt.get("content") else ""
    meta_title = og_title
    if not meta_title or meta_title.strip().lower() == "sbt":
        stitle = soup.find("title")
        meta_title = clean_text(stitle.get_text(" ", strip=True)) if stitle else f"{title} | SBT Japan"
    if not meta_title or meta_title.strip().lower() == "sbt":
        meta_title = f"{title} | SBT Japan" if title else NOT_AVAILABLE
    if not title:
        title = re.sub(r"^SBT\s*", "", meta_title) or NOT_AVAILABLE
    row["title"] = title
    row["meta_title"] = meta_title
    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc_tag.get("content")) if meta_desc_tag and meta_desc_tag.get("content") else NOT_AVAILABLE
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if "used-cars" in segments:
        idx = segments.index("used-cars")
        if idx + 1 < len(segments):
            row["make"] = _pretty_brand(segments[idx + 1])
        if idx + 2 < len(segments):
            row["model"] = _pretty_model(segments[idx + 2])
    header = text_all.split("Vehicle Details")[0] if "Vehicle Details" in text_all else text_all[:4000]
    price = NOT_AVAILABLE
    currency = NOT_AVAILABLE
    pm_num = re.search(r"Vehicle\s*Price\s*(US\$|USD|\$|JPY|¥)?\s*([\d,]+(?:\.\d+)?)", header, re.I)
    if pm_num:
        cur_token = (pm_num.group(1) or "").lower()
        val = clean_number(pm_num.group(2))
        if _is_reasonable_price(val):
            price = val
            if "jpy" in cur_token or "¥" in cur_token:
                currency = "JPY"
            elif "us$" in cur_token or "usd" in cur_token or "$" in cur_token:
                currency = "USD"
            else:
                context = header[pm_num.start():pm_num.end() + 25].lower()
                if "jpy" in context or "¥" in context:
                    currency = "JPY"
                elif "us$" in context or "usd" in context or "$" in context:
                    currency = "USD"
                else:
                    currency = "JPY"
    else:
        pm_ask = re.search(r"Vehicle\s*Price\s*Ask", header, re.I)
        if pm_ask:
            price = NOT_AVAILABLE
            currency = NOT_AVAILABLE
        else:
            pm2 = re.search(r"(US\$|USD|\$|JPY|¥)\s*[\d,]+(?:\.\d+)?", header, re.I)
            if pm2:
                price, currency = _extract_price_from_text(pm2.group(0), "JPY")
            else:
                pm3 = re.search(r"[\d,]{5,}(?:\.\d+)?", header)
                if pm3:
                    val = clean_number(pm3.group(0))
                    if _is_reasonable_price(val):
                        price = val
                        currency = "JPY"
    row["fob_price"] = price
    row["currency"] = currency
    mil = re.search(r"Mileage\s*([\d,]+)\s*km", header, re.I)
    if mil:
        specs["mileage_km"] = clean_number(mil.group(1))
    eng = re.search(r"Engine\s*([\d,]+)\s*cc", header, re.I)
    if eng:
        specs["engine_size_cc"] = clean_number(eng.group(1))
    tr = re.search(r"Transmission\s*([A-Za-z]+)", header, re.I)
    if tr:
        specs["transmission"] = _map_trans(tr.group(1))
    dr = re.search(r"Drive\s*([A-Za-z0-9]+)", header, re.I)
    if dr:
        specs["drivetrain"] = _map_drive(dr.group(1))
    st = re.search(r"Steering\s*([A-Za-z]+)", header, re.I)
    if st:
        specs["steering"] = _map_steering(st.group(1))
    fu = re.search(r"Fuel\s*([A-Za-z()]+)", header, re.I)
    if fu:
        specs["fuel"] = _map_fuel(fu.group(1))
    drs = re.search(r"Door\s*(\d+)", header, re.I)
    if drs:
        specs["doors"] = drs.group(1)
    sts = re.search(r"Seats\s*(\d+)", header, re.I)
    if sts:
        specs["seats"] = sts.group(1)
    vd_m = re.search(r"Vehicle\s+Details\s*(.*?)(?:Specifications|Car Options)", text_all, re.S | re.I)
    if vd_m:
        vd_lines = [clean_text(x) for x in vd_m.group(1).splitlines() if clean_text(x)]
        vd_pairs = parse_lines_pairs(vd_lines, ["Make", "Model", "Body color", "Body Type", "Doors", "Seats"])
        vd_low = {k.lower(): v for k, v in vd_pairs.items()}
        if vd_low.get("make"):
            row["make"] = _pretty_brand(vd_low["make"])
        if vd_low.get("model"):
            specs["model_code"] = vd_low["model"]
        if vd_low.get("body color"):
            specs["colour"] = _clean_colour(vd_low["body color"])
        if vd_low.get("body type"):
            specs["body_type"] = clean_text(vd_low["body type"])
        if vd_low.get("doors"):
            specs["doors"] = clean_number(vd_low["doors"])
        if vd_low.get("seats"):
            specs["seats"] = clean_number(vd_low["seats"])
    sp_m = re.search(r"Specifications\s*(.*?)(?:Car Options)", text_all, re.S | re.I)
    if sp_m:
        sp_lines = [clean_text(x) for x in sp_m.group(1).splitlines() if clean_text(x)]
        sp_pairs = parse_lines_pairs(sp_lines, ["Dimension", "M3", "Vehicle Weight", "Gross Vehicle Weight", "Max Loading Capacity"])
        sp_low = {k.lower(): v for k, v in sp_pairs.items()}
        if sp_low.get("dimension"):
            m_len = re.search(r"(\d+(?:\.\d+)?)", sp_low["dimension"])
            if m_len:
                specs["body_length"] = clean_number(m_len.group(1))
        if sp_low.get("m3"):
            m3v = clean_number(sp_low["m3"])
            if m3v:
                specs["dimension"] = m3v
    sub_m = re.search(r"\b([A-Z0-9-]+)\s+(20\d{2})\s+([A-Za-z ]+)", header)
    if sub_m:
        if "year" not in specs:
            specs["year"] = sub_m.group(2)
        if "body_type" not in specs:
            bt = clean_text(sub_m.group(3))
            if bt and len(bt) < 30:
                specs["body_type"] = bt
    if "year" not in specs:
        yr = extract_year(title)
        if yr:
            specs["year"] = yr
    if not specs.get("engine_size_cc"):
        ml = re.search(r"(\d+(?:\.\d+)?)\s*L\b", title, re.I)
        if ml:
            specs["engine_size_cc"] = str(int(round(float(ml.group(1)) * 1000)))
    loc_m = re.search(r"Inventory\s*location\s*[:\-]?\s*([^\n]+)", text_all, re.I)
    if loc_m:
        loc = clean_text(loc_m.group(1))
        parts = [p.strip() for p in loc.split(",") if p.strip()]
        if parts:
            last = parts[-1].strip()
            low = last.lower()
            if "japan" in low:
                row["country"] = "Japan"
            elif "england" in low or "uk" in low or "united kingdom" in low:
                row["country"] = "United Kingdom"
            elif "singapore" in low:
                row["country"] = "Singapore"
            elif "dubai" in low or "uae" in low:
                row["country"] = "UAE"
            elif "australia" in low:
                row["country"] = "Australia"
            else:
                row["country"] = last.title()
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
        if el.find(class_=re.compile(r"(check|tick|yes|ok|fa-check)", re.I)):
            return True
        t = el.get_text(" ", strip=True)
        return t.startswith(("✓", "✔", "●"))

    options_heading = soup.find(string=re.compile(r"Car\s+Options", re.I))
    container = None
    if options_heading:
        parent = options_heading.find_parent()
        for _ in range(6):
            if parent and parent.find(string=re.compile(r"Air Conditioner|Comfort", re.I)):
                container = parent
                break
            if parent:
                parent = parent.find_parent()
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
    row["features"] = join_pipe(features[:60]) if features else NOT_AVAILABLE
    remarks_text = ""
    stock_id_val = (row.get("source_stock_id") or "").strip()
    for el in soup.find_all(string=re.compile(r"^\s*Remarks\s*$", re.I)):
        parent = el.parent
        txt = ""
        if parent:
            p2 = parent.find_parent()
            if p2:
                full_txt = clean_text(p2.get_text(" ", strip=True))
                m_rem = re.search(r"Remarks\s*(.*)", full_txt, re.I)
                if m_rem:
                    txt = clean_text(m_rem.group(1))
        if txt and "I want to receive" not in txt and "Submit Stock Id" not in txt:
            remarks_text = txt
            break
    if not remarks_text:
        matches = list(re.finditer(
            r"Remarks\s*\n(.*?)(?=High\s+quality\s+is\s+our\s+pride|Certified\s+by\s+28-points|600\+\s+expert\s+staff|6,000\+\s+global|Reviews|SBT\s+offers|Share\s+this\s+item|$)",
            text_all, re.S | re.I,
        ))
        if matches:
            txt = clean_text(matches[-1].group(1))
            if "I want to receive" not in txt and "Submit Stock Id" not in txt:
                remarks_text = txt
    if remarks_text:
        remarks_text = re.sub(r"I want to receive special promotions.*", "", remarks_text, flags=re.I).strip()
        remarks_text = re.sub(r"High quality is our pride.*", "", remarks_text, flags=re.I).strip()
        remarks_text = re.sub(r"Certified by 28-points.*", "", remarks_text, flags=re.I).strip()
        if remarks_text.lower() in ("", "sbt jpy 1.0k discount", "sbt jpy 2.0k discount"):
            remarks_text = ""
        if stock_id_val and remarks_text.strip().upper() == stock_id_val.upper():
            remarks_text = ""
        if len(remarks_text.strip()) < 3:
            remarks_text = ""
        if re.fullmatch(r"[A-Z0-9\-_]{3,20}", remarks_text.strip()):
            remarks_text = ""
    row["description"] = f"<p>{remarks_text}</p>" if remarks_text else NOT_AVAILABLE
    stock_id = row.get("source_stock_id")
    image_urls = []
    seen_img = set()
    for m in re.finditer(r"https?://img\.sbtjapan\.com/(?:dealercarphoto|img/carphoto)/[^\"'\s<>]+", str(soup)):
        u = m.group(0)
        if "/html/template/" in u.lower() or "signup" in u.lower() or "coupon" in u.lower():
            continue
        if stock_id and stock_id.lower() not in u.lower():
            continue
        clean_u = u.split("?")[0]
        if clean_u not in seen_img:
            seen_img.add(clean_u)
            image_urls.append(clean_u)
    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 2: BE FORWARD
# ============================================================
def parse_beforward(soup, url):
    text_all = visible_text(soup)
    product = find_vehicle_jsonld(soup)
    jf = jsonld_fields(product)
    row = {"specs": {}}
    specs = row["specs"]
    if jf.get("make"):
        row["make"] = jf["make"]
    if jf.get("model"):
        row["model"] = jf["model"]
    if jf.get("year"):
        specs["year"] = jf["year"]
    if jf.get("body_type"):
        specs["body_type"] = jf["body_type"]
    if jf.get("drivetrain"):
        specs["drivetrain"] = jf["drivetrain"]
    if jf.get("transmission"):
        specs["transmission"] = jf["transmission"]
    if jf.get("fuel"):
        specs["fuel"] = jf["fuel"]
    if jf.get("colour"):
        specs["colour"] = jf["colour"]
    header = text_all.split("SPECS")[0] if "SPECS" in text_all else text_all[:4000]
    ogt = soup.find("meta", property="og:title")
    og_title = clean_text(ogt.get("content")) if ogt and ogt.get("content") else ""
    meta_title = og_title
    title = re.sub(r"^BE\s*FORWARD\s*:\s*", "", og_title, flags=re.I).strip() if og_title else ""
    h1 = soup.find("h1")
    h1_text = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if h1_text and len(h1_text) > len(title):
        title = h1_text
    if not title:
        title = NOT_AVAILABLE
    row["title"] = title
    row["meta_title"] = meta_title or title
    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc_tag.get("content")) if meta_desc_tag and meta_desc_tag.get("content") else NOT_AVAILABLE
    if "year" not in specs and title != NOT_AVAILABLE:
        yr = extract_year(title)
        if yr:
            specs["year"] = yr
    price = NOT_AVAILABLE
    currency = "USD"
    if jf.get("fob_price"):
        price = jf["fob_price"]
        currency = jf.get("currency") or "USD"
    else:
        search_area = header
        if title != NOT_AVAILABLE and title in header:
            idx = header.find(title)
            search_area = header[idx + len(title):]
        pm = re.search(r"(?<!Total )\bPrice\b\s*[:\-]?\s*\n?\s*(Ask|(?:US\$|USD|\$)\s*[\d,]+(?:\.\d+)?)", search_area, re.I)
        if pm:
            pval = clean_text(pm.group(1))
            if pval.lower() != "ask":
                val, cur = _extract_price_from_text(pval, "USD")
                if _is_reasonable_price(val):
                    price = val
                    currency = cur
        if price == NOT_AVAILABLE:
            pm2 = re.search(r"(?:US\$|USD|\$)\s*([\d,]+(?:\.\d+)?)", search_area, re.I)
            if pm2:
                val = clean_number(pm2.group(1))
                if _is_reasonable_price(val):
                    price = val
        if price == NOT_AVAILABLE:
            pm3 = re.search(r"(?:US\$|USD|\$)\s*([\d,]+(?:\.\d+)?)", header, re.I)
            if pm3:
                val = clean_number(pm3.group(1))
                if _is_reasonable_price(val):
                    price = val
    row["fob_price"] = price
    row["currency"] = currency if price != NOT_AVAILABLE else NOT_AVAILABLE
    specs_block = ""
    sp_m = re.search(r"SPECS\s*(.*?)(?=Remarks|FEATURES|STEP\s*1|SHIPPING\s*DESTINATION|GET\s+A\s+PRICE\s+QUOTE|$)", text_all, re.S | re.I)
    if sp_m:
        specs_block = sp_m.group(1)
    specs_lines = [clean_text(x) for x in specs_block.splitlines() if clean_text(x)]
    labels = [
        "Ref No.", "Ref No", "Chassis #", "Chassis No.", "Chassis No", "Chassis",
        "Model Code", "Transmission", "Mileage", "Year", "Registration Year",
        "Engine", "Fuel", "Drive", "Steering",
        "Ext. Color", "Ext.Color", "Color", "Seats", "Doors",
        "Dimension", "M3", "Location", "Sub Ref No.", "Sub Ref No",
        "VehicleClass", "Body Type", "Weight", "Engine Size", "Engine Code",
        "Version/Class", "Transmiss.", "Max.Cap",
    ]
    pairs = parse_lines_pairs(specs_lines, labels)
    low = {k.lower().rstrip(".").strip(): v for k, v in pairs.items()}
    # BE FORWARD detail rows commonly contain two label/value pairs per row.
    for tr in clean_visible_soup(soup).find_all("tr"):
        cells = tr.find_all(["th", "td"])
        for pos in range(0, len(cells) - 1, 2):
            label = clean_text(cells[pos].get_text(" ", strip=True)).lower().rstrip(":").strip()
            value = clean_text(cells[pos + 1].get_text(" ", strip=True))
            if label and value and value not in ("-", "—", "–"):
                low[label] = value
    stock_id_raw = low.get("ref no") or None
    if not _is_valid_stock_id(stock_id_raw):
        stock_id_raw = None
    if not stock_id_raw:
        hm = re.search(r"(?:Stock\s*No\.?|Ref\s*No\.?)\s*([A-Z0-9\-]{4,})", header, re.I)
        if hm and _is_valid_stock_id(hm.group(1)):
            stock_id_raw = hm.group(1)
    if not stock_id_raw:
        segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
        if "id" in segments:
            idx = segments.index("id")
            if idx > 0:
                cand = segments[idx - 1].upper()
                if _is_valid_stock_id(cand):
                    stock_id_raw = cand
    row["source_stock_id"] = stock_id_raw or NOT_AVAILABLE
    if not specs.get("year") and low.get("year"):
        yr = extract_year(low["year"])
        if yr:
            specs["year"] = yr
    registration_value = low.get("registration year") or low.get("registration year/month")
    if not specs.get("year") and registration_value:
        yr = extract_year(registration_value)
        if yr:
            specs["year"] = yr
    if low.get("mileage"):
        if re.search(r"\b(?:hrs?|hours?)\b", low["mileage"], re.I):
            hours = _extract_operating_hours(low["mileage"], is_machinery=True)
            if hours is not None: specs["operating_hours"] = hours
        else:
            mv = normalize_mileage(low["mileage"])
            if mv is not None: specs["mileage_km"] = mv
    if low.get("engine") or low.get("engine size"):
        specs["engine_size_cc"] = normalize_cc(low.get("engine") or low.get("engine size"))
    if low.get("engine code"):
        specs["engine_code"] = clean_text(low["engine code"])
    if low.get("version/class"):
        specs["grade"] = clean_text(low["version/class"])
    if low.get("weight"):
        specs["curb_weight_kg"] = clean_number(low["weight"])
    if not specs.get("fuel") and low.get("fuel"):
        f = _map_fuel(low["fuel"])
        if f != NOT_AVAILABLE:
            specs["fuel"] = f
    if not specs.get("drivetrain") and low.get("drive"):
        d = _map_drive(low["drive"])
        if d != NOT_AVAILABLE:
            specs["drivetrain"] = d
    if not specs.get("steering") and low.get("steering"):
        s = _map_steering(low["steering"])
        if s != NOT_AVAILABLE:
            specs["steering"] = s
    if not specs.get("colour") and (low.get("ext. color") or low.get("ext.color") or low.get("color")):
        c = _clean_colour(low.get("ext. color") or low.get("ext.color") or low.get("color"))
        if c != NOT_AVAILABLE:
            specs["colour"] = c
    if low.get("seats"):
        specs["seats"] = clean_number(low["seats"])
    if low.get("doors"):
        specs["doors"] = clean_number(low["doors"])
    if low.get("dimension"):
        specs["dimension"] = clean_text(low["dimension"])
        dims = re.findall(r"\d+(?:\.\d+)?", low["dimension"])
        if dims:
            specs["body_length"] = dims[0]
            if len(dims) > 1: specs["width"] = dims[1]
            if len(dims) > 2: specs["height"] = dims[2]
    if low.get("m3"):
        m3v = clean_number(low["m3"])
        if m3v:
            specs["volume_m3"] = m3v
    if low.get("model code"):
        mc = clean_text(low["model code"])
        if mc not in ("-", ""):
            specs["model_code"] = mc
    ch = low.get("chassis #") or low.get("chassis no") or low.get("chassis")
    if ch:
        ch_clean = clean_text(ch).strip(" :#")
        if ch_clean and ch_clean.lower() not in ("no", "no.", "#", "-", ":", "n/a"):
            specs["chassis_number"] = ch_clean
    trans_value = low.get("transmission") or low.get("transmiss.")
    if not specs.get("transmission") and trans_value:
        t = _map_trans(trans_value)
        if t != NOT_AVAILABLE:
            specs["transmission"] = t
    if not specs.get("body_type") and (low.get("vehicleclass") or low.get("body type")):
        vc = clean_text(low.get("vehicleclass") or low.get("body type"))
        m_bt = re.search(r"\b(SUV|Minivan|Hatchback|Sedan|Van|Coupe|Truck|Pickup|Wagon|Bus|Machinery|Excavator|Loader|Tractor)\b", vc, re.I)
        if m_bt:
            specs["body_type"] = m_bt.group(1).title()
    if "seats" not in specs:
        ms = re.search(r"\b(\d+)\s*SEATS?\b", header, re.I)
        if ms:
            specs["seats"] = ms.group(1)
    if "doors" not in specs:
        md = re.search(r"\b(\d+)\s*DOORS?\b", header, re.I)
        if md:
            specs["doors"] = md.group(1)
    if "body_type" not in specs:
        m_sum = re.search(r"\b\d{3,4}\s+(SUV|Minivan|Hatchback|Sedan|Van|Coupe|Truck|Pickup|Wagon|Bus)\b", header, re.I)
        if m_sum:
            specs["body_type"] = m_sum.group(1).title()
    loc = low.get("location", "")
    if loc:
        lv = loc.lower()
        if any(x in lv for x in ("osaka", "tokyo", "nagoya", "yokohama", "japan")):
            row["country"] = "Japan"
        elif "united kingdom" in lv or "uk" in lv or "london" in lv:
            row["country"] = "United Kingdom"
        elif "australia" in lv:
            row["country"] = "Australia"
        elif "singapore" in lv:
            row["country"] = "Singapore"
        elif "uae" in lv or "dubai" in lv:
            row["country"] = "UAE"
        else:
            row["country"] = loc.title()
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if len(segments) >= 2:
        if not row.get("make"):
            row["make"] = _pretty_brand(segments[0])
        if not row.get("model"):
            row["model"] = _pretty_model(segments[1])
    features = []
    seen = set()
    feat_heading = soup.find(string=re.compile(r"^\s*FEATURES\s*$", re.I))
    if feat_heading:
        parent = feat_heading.find_parent()
        container = parent
        for _ in range(5):
            if container and len(container.find_all(["div", "span", "li"])) >= 8:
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
                active = False
                if any(x in cls for x in ("active", "available", "orange", "checked", "on", "selected")):
                    active = True
                elif "background" in style and ("orange" in style or "#f" in style or "#ff" in style):
                    active = True
                elif "color" in style and ("orange" in style or "#f" in style):
                    active = True
                if active:
                    up = t.upper()
                    if up not in seen:
                        seen.add(up)
                        features.append(up)
    row["features"] = join_pipe(features[:60]) if features else NOT_AVAILABLE
    remarks = ""
    rm = re.search(r"Remarks\s*\n(.*?)(?=STEP\s*1|SHIPPING\s*DESTINATION|GET\s+A\s+PRICE\s+QUOTE|$)", text_all, re.S | re.I)
    if rm:
        remarks = clean_text(rm.group(1))
        remarks = re.sub(r"Get\s+discount.*", "", remarks, flags=re.I).strip()
    row["description"] = f"<p>{remarks}</p>" if remarks else NOT_AVAILABLE
    hours_val = _extract_operating_hours(remarks, is_machinery=True)
    if hours_val:
        specs["operating_hours"] = hours_val
        row["condition"] = row.get("condition") or "used"
    image_urls = []
    seen_img = set()
    stock_id_for_img = stock_id_raw
    if stock_id_for_img:
        for m in re.finditer(r"https?://image-cdn\.beforward\.jp/(?:large|small)/[^\"'\s<>]+", str(soup)):
            u = m.group(0).replace("&amp;", "&")
            u_large = re.sub(r"/small/", "/large/", u, flags=re.I)
            if stock_id_for_img.lower() not in u_large.lower():
                continue
            if not re.search(r"\.(jpg|jpeg|png)", u_large, re.I):
                continue
            key = u_large.split("?")[0].rsplit("/", 1)[-1]
            if key not in seen_img:
                seen_img.add(key)
                image_urls.append(u_large.split("?")[0])
    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 3: JAPAN PARTNER
# ============================================================
def parse_japan_partner(soup, url):
    text_all = visible_text(soup)
    row = {"specs": {}}
    specs = row["specs"]
    product = find_vehicle_jsonld(soup)
    jf = jsonld_fields(product)
    for key in ("title", "make", "model"):
        if jf.get(key): row[key] = jf[key]
    for key in ("year", "mileage_km", "engine_size_cc", "engine_number", "transmission", "fuel", "drivetrain", "steering", "body_type", "colour", "seats", "doors", "chassis_number"):
        if jf.get(key): specs[key] = jf[key]
    if jf.get("fob_price"):
        row["fob_price"] = jf["fob_price"]
        row["currency"] = jf.get("currency") or "USD"
    header = text_all.split("GENERAL CHARACTERISTICS")[0] if "GENERAL CHARACTERISTICS" in text_all else text_all[:4000]
    h1 = soup.find("h1")
    h1_text = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    sold_detected = False
    if re.search(r"\bSOLD\b", header[:2500]):
        sold_detected = True
    if h1_text and re.search(r"\bSOLD\b", h1_text):
        sold_detected = True
    for el in soup.find_all(["span", "div", "p", "strong", "h2", "h3"], string=re.compile(r"^\s*SOLD\s*$", re.I)):
        sold_detected = True
        break
    if sold_detected:
        return {"skip": True, "skip_reason": "SOLD"}
    m = re.search(r"STOCK\s*NO\.?\s*(\d+)", header, re.I)
    if m:
        row["source_stock_id"] = m.group(1)
    title = h1_text
    if not title:
        tm = re.search(r"STOCK\s*NO\.?\s*\d+\s*\n\s*([^\n]+)", header, re.I)
        title = clean_text(tm.group(1)) if tm else NOT_AVAILABLE
    row["title"] = title
    ogt = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else title
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE
    pm = re.search(r"\bPrice\s*[:\-]?\s*\$\s*([\d,]+(?:\.\d+)?)", header, re.I)
    if pm:
        val = clean_number(pm.group(1))
        row["fob_price"] = val if _is_reasonable_price(val) else NOT_AVAILABLE
    else:
        row["fob_price"] = NOT_AVAILABLE
    row["currency"] = "USD" if row["fob_price"] != NOT_AVAILABLE else NOT_AVAILABLE
    gm = re.search(r"GENERAL\s+CHARACTERISTICS\s*(.*?)(?:CONDITION\s+OF|AIR\s+BAGS|OPTIONS\s+OF)", text_all, re.S | re.I)
    block = gm.group(1) if gm else ""
    block_lines = [clean_text(x) for x in block.splitlines() if clean_text(x)]
    labels = [
        "First registration", "Manufacture date", "Engine type", "Transmission",
        "Fuel", "Capacity", "Color", "Chassis No", "Type", "Displacement",
        "Turbo", "Drive", "Steering Wheel", "Mileage", "Vehicle Type", "Grade", "Dispalcement",
    ]
    pairs = parse_lines_pairs(block_lines, labels)
    low = {k.lower(): v for k, v in pairs.items()}
    if low.get("first registration"):
        yr = extract_year(low["first registration"])
        if yr:
            specs["year"] = yr
    if "year" not in specs and meta_desc:
        yr = extract_year(meta_desc)
        if yr:
            specs["year"] = yr
    if "year" not in specs:
        yr = extract_year(title)
        if yr:
            specs["year"] = yr
    if low.get("engine type"):
        specs["engine_number"] = clean_text(low["engine type"])
    if low.get("grade"):
        specs["model_code"] = clean_text(low["grade"])
    if low.get("type"):
        specs["model_code"] = clean_text(low["type"])
    if low.get("transmission"):
        specs["transmission"] = _map_trans(low["transmission"])
    if low.get("fuel"):
        specs["fuel"] = _map_fuel(low["fuel"])
    if low.get("capacity"):
        m_seat = re.search(r"(\d+)", low["capacity"])
        if m_seat:
            specs["seats"] = m_seat.group(1)
    if low.get("color"):
        specs["colour"] = _clean_colour(low["color"])
    if low.get("chassis no"):
        ch = clean_text(low["chassis no"]).strip(" :#")
        if "*" not in ch and ch not in ("", "-"):
            specs["chassis_number"] = ch
    displacement_value = low.get("displacement") or low.get("dispalcement")
    if displacement_value:
        disp = normalize_cc(displacement_value)
        if disp and int(float(disp)) > 0:
            specs["engine_size_cc"] = disp
    if low.get("drive"):
        specs["drivetrain"] = _map_drive(low["drive"])
    if low.get("steering wheel"):
        specs["steering"] = _map_steering(low["steering wheel"])
    if low.get("mileage"):
        mv = clean_text(low["mileage"])
        hours = _extract_operating_hours(mv, is_machinery=True)
        if hours is not None:
            specs["operating_hours"] = hours
            specs.pop("mileage_km", None)
        else:
            mm = re.search(r"([\d,]+)\s*km", mv, re.I)
            if mm:
                specs["mileage_km"] = clean_number(mm.group(1))
            elif re.match(r"^[\d,]+$", mv):
                specs["mileage_km"] = clean_number(mv)
            else:
                mm2 = re.search(r"([\d,]+)", mv)
                if mm2 and "mile" not in mv.lower():
                    specs["mileage_km"] = clean_number(mm2.group(1))
    if low.get("vehicle type"):
        vt = clean_text(low["vehicle type"])
        specs["body_type"] = vt.title() if vt.islower() else vt
    cm = re.search(r"Condition\s*\n?\s*(used|new)\b", text_all, re.I)
    if cm:
        nu = explicit_new_used(cm.group(1))
        if nu != NOT_AVAILABLE:
            row["condition"] = nu
    elif low.get("condition"):
        nu = explicit_new_used(low["condition"])
        if nu != NOT_AVAILABLE:
            row["condition"] = nu
    features = []
    seen = set()

    def add_feat(t):
        t = clean_text(t).strip(" ,.-")
        if not t or len(t) > 35:
            return
        if "." in t and len(t.split()) > 2:
            return
        if re.search(r"repainted|mileage unknown|unknown", t, re.I):
            return
        up = t.upper()
        if up in UI_FEATURE_WORDS or up in seen:
            return
        if re.match(r"^\d{3,4}\s*CC$", up):
            if "engine_size_cc" not in specs:
                specs["engine_size_cc"] = re.search(r"\d{3,4}", up).group(0)
            return
        if up == "PS":
            up = "POWER STEERING"
        elif up == "PW":
            up = "POWER WINDOWS"
        elif up == "NAVI":
            up = "NAVIGATION"
        seen.add(up)
        features.append(up)

    sn = re.search(r"Special\s*Notes\s*[:\-]\s*([^\n]+)", header, re.I)
    if sn:
        for item in re.split(r"[,|]", sn.group(1)):
            add_feat(item)
    opt_m = re.search(r"OPTIONS\s+OF\s+[^\n]+\s*\n\s*([^\n]+)", text_all, re.I)
    if opt_m:
        for item in re.split(r"[,|]", opt_m.group(1)):
            add_feat(item)
    row["features"] = join_pipe(features[:60]) if features else NOT_AVAILABLE
    desc_parts = []
    if features:
        desc_parts.append(", ".join(features))
    if meta_desc:
        desc_parts.append(meta_desc)
    if desc_parts:
        row["description"] = "".join(f"<p>{p}</p>" for p in desc_parts)
    else:
        row["description"] = NOT_AVAILABLE
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if "Auto" in segments:
        idx = segments.index("Auto")
        if idx + 2 < len(segments):
            row["make"] = _pretty_brand(segments[idx + 2])
        if idx + 3 < len(segments):
            row["model"] = _pretty_model(segments[idx + 3])
    row["country"] = "Japan"
    folder = None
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
# SITE 4: ONE2CAR (JSON-LD priority)
# ============================================================
def parse_one2car(soup, url):
    row = {"specs": {}}
    specs = row["specs"]
    product = find_vehicle_jsonld(soup)
    jf = jsonld_fields(product)
    if jf.get("title"): row["title"] = jf["title"]
    if jf.get("make"): row["make"] = jf["make"]
    if jf.get("model"): row["model"] = jf["model"]
    if jf.get("year"): specs["year"] = jf["year"]
    if jf.get("body_type"): specs["body_type"] = jf["body_type"]
    if jf.get("fuel"): specs["fuel"] = jf["fuel"]
    if jf.get("colour"): specs["colour"] = jf["colour"]
    if jf.get("mileage_km"): specs["mileage_km"] = jf["mileage_km"]
    if jf.get("engine_size_cc"): specs["engine_size_cc"] = jf["engine_size_cc"]
    if jf.get("transmission"): specs["transmission"] = jf["transmission"]
    if jf.get("seats"): specs["seats"] = jf["seats"]
    if jf.get("doors"): specs["doors"] = jf["doors"]
    if jf.get("chassis_number"): specs["chassis_number"] = jf["chassis_number"]
    if jf.get("fob_price"):
        row["fob_price"] = jf["fob_price"]
        row["currency"] = jf.get("currency") or "THB"
    if jf.get("condition"): row["condition"] = jf["condition"].lower()
    if jf.get("source_stock_id"): row["source_stock_id"] = jf["source_stock_id"]
    if jf.get("description_raw"):
        row["description"] = _text_to_html(jf["description_raw"])

    def get_meta(name):
        tag = soup.find("meta", attrs={"name": name})
        return clean_text(tag.get("content")) if tag and tag.get("content") else None

    wt_make = get_meta("WT.z_make")
    if wt_make and not row.get("make"):
        row["make"] = _pretty_brand(wt_make)
    wt_model = get_meta("WT.z_model")
    if wt_model and not row.get("model"):
        row["model"] = _pretty_model(wt_model)
    wt_year = get_meta("WT.z_year")
    if wt_year and "year" not in specs:
        yr = extract_year(wt_year)
        if yr:
            specs["year"] = yr
    wt_fuel = get_meta("WT.z_Fueltype")
    if wt_fuel and "fuel" not in specs:
        f = _map_fuel(wt_fuel)
        if f != NOT_AVAILABLE:
            specs["fuel"] = f
    wt_trans = get_meta("WT.z_transmission")
    if wt_trans and "transmission" not in specs:
        t = _map_trans(wt_trans)
        if t != NOT_AVAILABLE:
            specs["transmission"] = t
    wt_price = get_meta("WT.z_price")
    if wt_price and row.get("fob_price") in (None, NOT_AVAILABLE):
        val = clean_number(wt_price)
        if _is_reasonable_price(val):
            row["fob_price"] = val
            row["currency"] = "THB"
    cad_engine = get_meta("ga:cad:details:engine_cc")
    if cad_engine and "engine_size_cc" not in specs:
        cc = normalize_cc(cad_engine)
        if cc:
            specs["engine_size_cc"] = cc
    cad_body = get_meta("ga:cad:details:body_type")
    if cad_body and "body_type" not in specs:
        specs["body_type"] = clean_text(cad_body)
    cad_type = get_meta("ga:cad:details:type")
    if cad_type and not row.get("condition"):
        cond = explicit_new_used(cad_type)
        if cond != NOT_AVAILABLE:
            row["condition"] = cond

    m = re.search(r"/(\d{6,})", url)
    if m and not row.get("source_stock_id"):
        row["source_stock_id"] = m.group(1)

    for el in soup.find_all(attrs={"data-listing": True}):
        raw = el.get("data-listing")
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if isinstance(data, dict):
            cond = data.get("condition")
            if cond and not row.get("condition"):
                cval = str(cond).strip().lower()
                if "used" in cval:
                    row["condition"] = "used"
                elif "new" in cval:
                    row["condition"] = "new"
            if data.get("year") and "year" not in specs:
                yr = extract_year(data.get("year"))
                if yr:
                    specs["year"] = yr
            if data.get("make") and not row.get("make"):
                row["make"] = _pretty_brand(data.get("make"))
            if data.get("model") and not row.get("model"):
                row["model"] = _pretty_model(data.get("model"))
            if data.get("price") and row.get("fob_price") in (None, NOT_AVAILABLE):
                val = clean_number(data.get("price"))
                if _is_reasonable_price(val):
                    row["fob_price"] = val
                    row["currency"] = "THB"

    if not row.get("title"):
        h1 = soup.find("h1")
        if h1:
            row["title"] = clean_text(h1.get_text(" ", strip=True))
        else:
            ogt = soup.find("meta", property="og:title")
            row["title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else NOT_AVAILABLE

    ogt = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else row.get("title", NOT_AVAILABLE)
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE

    if row.get("description") in (None, NOT_AVAILABLE):
        desc_node = soup.select_one('span[itemprop="description"]') or soup.select_one("#c-tab__pane-desc")
        if desc_node:
            raw_fragment = desc_node.decode_contents()
            dsoup = BeautifulSoup(raw_fragment, "html.parser")
            for a in dsoup.find_all("a"):
                a.replace_with(a.get_text(" ", strip=True))
            for tag in dsoup(["script", "style", "iframe", "img", "noscript", "svg"]):
                tag.decompose()
            allowed = {"p", "br", "strong", "b", "em", "i", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
            for tag in dsoup.find_all(True):
                if tag.name in ("html", "body"):
                    continue
                if tag.name not in allowed:
                    tag.unwrap()
                else:
                    tag.attrs = {}
            parts = [str(child) for child in dsoup.contents]
            html_str = "".join(parts).strip()
            html_str = re.sub(r"</?(?:html|body)[^>]*>", "", html_str, flags=re.I).strip()
            if html_str:
                row["description"] = html_str
        if row.get("description") in (None, NOT_AVAILABLE) and meta_desc:
            row["description"] = f"<p>{meta_desc}</p>"

    desc_plain = BeautifulSoup(row.get("description") or "", "lxml").get_text(" ", strip=True) if row.get("description") != NOT_AVAILABLE else ""

    spec_pane = soup.select_one("#tab-specifications")
    if spec_pane:
        for div in spec_pane.select("div.u-border-bottom"):
            spans = div.find_all("span", recursive=False)
            if len(spans) < 2:
                spans = [s for s in div.find_all("span") if clean_text(s.get_text())]
            if len(spans) < 2:
                continue
            label = clean_text(spans[0].get_text(" ", strip=True))
            value = clean_text(spans[-1].get_text(" ", strip=True))
            if not label or not value:
                continue
            ll = label.lower()
            if ll == "transmission" and "transmission" not in specs:
                specs["transmission"] = _map_trans(value)
            elif ll == "doors":
                specs["doors"] = clean_number(value)
            elif ll in ("seat capacity", "seats") and "seats" not in specs:
                specs["seats"] = clean_number(value)
            elif ll in ("engine cc", "engine size") and "engine_size_cc" not in specs:
                specs["engine_size_cc"] = normalize_cc(value)
            elif ll in ("fuel type", "fuel") and "fuel" not in specs:
                specs["fuel"] = _map_fuel(value)
            elif ll in ("drive", "drivetrain", "drive type", "drive system", "drive train") and "drivetrain" not in specs:
                specs["drivetrain"] = _map_drive(value)
            elif ll in ("steering", "steering type") and "steering" not in specs:
                specs["steering"] = _map_steering(value)
            elif ll in ("color", "colour", "exterior color") and "colour" not in specs:
                specs["colour"] = _clean_colour(value)
            elif ll in ("length (mm)", "width (mm)", "height (mm)", "wheelbase (mm)"):
                vlen = clean_number(value)
                if vlen:
                    key = {"length (mm)": "body_length", "width (mm)": "width", "height (mm)": "height", "wheelbase (mm)": "wheelbase"}[ll]
                    specs.setdefault(key, clean_number(float(vlen) / 1000.0))
            elif ll in ("power", "maximum power", "horsepower"):
                specs["horsepower"] = clean_number(value)
            elif ll in ("maximum torque", "torque"):
                specs["torque"] = clean_text(value)
            elif ll in ("kerb weight", "curb weight"):
                specs["curb_weight_kg"] = clean_number(value)
            elif ll in ("fuel tank capacity", "fuel tank"):
                specs["fuel_tank_l"] = clean_number(value)
            elif ll in ("gears", "number of gears"):
                specs["gear_count"] = clean_number(value)
            elif ll in ("gear type", "gearbox"):
                specs["gear_type"] = clean_text(value)
            elif ll == "mileage" and "mileage_km" not in specs:
                mv = normalize_mileage(value)
                if mv:
                    specs["mileage_km"] = mv
            elif ll in ("year", "registration year") and "year" not in specs:
                yr = extract_year(value)
                if yr:
                    specs["year"] = yr
            elif ll in ("model code", "variant") and "model_code" not in specs:
                specs["model_code"] = clean_text(value)

    title = row.get("title") or ""
    brands = ["Mercedes-Benz", "Mercedes Benz", "Suzuki", "Isuzu", "Ford", "Toyota",
              "Honda", "Nissan", "Mitsubishi", "Mazda", "Hyundai", "BMW", "MG",
              "Aion", "Volvo", "Audi", "Lexus", "Kia", "Chevrolet", "Subaru"]
    if not row.get("make"):
        for b in brands:
            if re.search(r"\b" + re.escape(b) + r"\b", title, re.I):
                row["make"] = _pretty_brand(b)
                break
    if not row.get("model") and row.get("make"):
        after = re.sub(r"^\s*\d{4}\s+", "", title)
        after = re.sub(r"^\s*" + re.escape(str(row["make"])) + r"\s*", "", after, flags=re.I)
        model_token = after.split()[0] if after.split() else ""
        if model_token:
            row["model"] = clean_text(model_token).upper() if len(model_token) <= 4 else _pretty_model(model_token)
    if "year" not in specs:
        yr = extract_year(title)
        if yr:
            specs["year"] = yr
    if row.get("fob_price") in (None, NOT_AVAILABLE):
        mp = re.search(r"ราคา\s*([\d,]+)\s*บาท", desc_plain, re.I)
        if mp:
            val = clean_number(mp.group(1))
            if _is_reasonable_price(val):
                row["fob_price"] = val
                row["currency"] = "THB"
    if "mileage_km" not in specs:
        mm = re.search(r"เลขไมล์\s*:?\s*([\d,]+)", desc_plain, re.I)
        if mm:
            specs["mileage_km"] = clean_number(mm.group(1))
    if "engine_size_cc" not in specs:
        ml = re.search(r"(\d\.\d)\s*(?:L)?", title)
        if ml:
            specs["engine_size_cc"] = str(int(round(float(ml.group(1)) * 1000)))
    if "model_code" not in specs and desc_plain:
        m_mc = re.search(r"\(([A-Z0-9]{8,})\)", desc_plain)
        if m_mc:
            specs["model_code"] = m_mc.group(1)
    row["country"] = "Thailand"
    html_str = str(soup)
    folder = None
    mf = re.search(r"/(\d+)/gallery_", html_str)
    if mf:
        folder = mf.group(1)
    image_urls = []
    seen_img = set()
    if folder:
        pat = re.compile(r"https?://[a-z0-9.-]*icarcdn\.com/" + re.escape(folder) + r"/gallery_[^\"'\s<>]+", re.I)
        for m in pat.finditer(html_str):
            u = m.group(0).replace("&amp;", "&")
            u2 = u.split("?")[0]
            u2 = re.sub(r"\.webp$", "", u2, flags=re.I)
            if u2 not in seen_img:
                seen_img.add(u2)
                image_urls.append(u2)
    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 5: GUAZI
# ============================================================
def parse_guazi(soup, url):
    row = parse_generic(soup, url)
    specs = row.setdefault("specs", {})
    # Guazi exposes its complete key specification grid as label/value spans.
    for item in soup.select("[class*='itemText']"):
        label_node = item.select_one("[class*='label']")
        value_node = item.select_one("[class*='valueText']") or item.select_one("[class*='value']")
        if not label_node or not value_node: continue
        label = clean_text(label_node.get_text(" ", strip=True)).lower()
        value = clean_text(value_node.get_text(" ", strip=True))
        if not value or value in ("-", "—", "–"): continue
        if label == "item no" and row.get("source_stock_id") in (None, "", NOT_AVAILABLE): row["source_stock_id"] = value
        elif label == "vin" and "*" not in value: specs["chassis_number"] = value
        elif label == "mfg. date": specs["manufacture_date"] = value
        elif label == "1st reg. date": specs["first_registration_date"] = value
        elif label == "model year": specs["year"] = extract_year(value) or value
        elif label.startswith("mileage"): specs["mileage_km"] = normalize_mileage(value)
        elif label == "fuel type": specs["fuel"] = _map_fuel(value)
        elif label == "transmission": specs["transmission"] = _map_trans(value)
        elif label == "engine": specs["engine_size_cc"] = normalize_cc(value)
        elif label.startswith("horsepower"): specs["horsepower"] = clean_number(value)
        elif label in ("drive train", "drivetrain"): specs["drivetrain"] = _map_drive(value)
        elif label == "body style": specs["body_type"] = clean_text(value)
        elif label == "seats": specs["seats"] = clean_number(value)
        elif label == "doors": specs["doors"] = clean_number(value)
        elif label == "exterior color": specs["colour"] = _clean_colour(value)
        elif label.startswith("dimension"):
            specs["dimension"] = value
            dims = re.findall(r"\d+(?:\.\d+)?", value)
            if dims:
                specs["body_length"] = str(round(float(dims[0]) / 1000, 3))
                if len(dims) > 1: specs["width"] = str(round(float(dims[1]) / 1000, 3))
                if len(dims) > 2: specs["height"] = str(round(float(dims[2]) / 1000, 3))
        elif label == "curb weight (kg)": specs["curb_weight_kg"] = clean_number(value)
        elif label == "steering": specs["steering"] = _map_steering(value)
        elif label == "location": row["location"] = value
    path = urlparse(url).path
    slug = path.rsplit("/", 1)[-1]
    slug = re.sub(r"\.html$", "", slug, flags=re.I)
    slug = slug.strip("-").lower()
    parts = [p for p in slug.split("-") if p]
    if parts:
        last_tok = parts[-1]
        if re.fullmatch(r"[a-z0-9]{6,}", last_tok) and not re.fullmatch(r"\d+", last_tok):
            if row.get("source_stock_id") in (None, "", NOT_AVAILABLE):
                row["source_stock_id"] = last_tok.upper()
    m_year = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", slug)
    if m_year:
        specs["year"] = m_year.group(1)
    m_km = re.search(r"(\d+)\s*km", slug, re.I)
    if m_km and "mileage_km" not in specs:
        specs["mileage_km"] = m_km.group(1)
    if "engine_size_cc" not in specs:
        m_eng = re.search(r"(?:^|-)(\d{1,2}(?:[._-]\d)?)l(?:-|$)", slug, re.I)
        if m_eng:
            raw_eng = m_eng.group(1).replace("-", ".").replace("_", ".")
            try:
                val = float(raw_eng)
                if val >= 10:
                    val = val / 10.0
                specs["engine_size_cc"] = str(int(round(val * 1000)))
            except Exception:
                pass
    if "transmission" not in specs:
        if re.search(r"(?:^|-)(?:at|automatic)(?:-|$)", slug, re.I):
            specs["transmission"] = "Automatic"
        elif re.search(r"(?:^|-)(?:mt|manual)(?:-|$)", slug, re.I):
            specs["transmission"] = "Manual"
    if "drivetrain" not in specs:
        m_dr = re.search(r"(?:^|-)(\dwd|awd)(?:-|$)", slug, re.I)
        if m_dr:
            specs["drivetrain"] = _map_drive(m_dr.group(1))
    if "seats" not in specs:
        m_seats = re.search(r"(\d+)[\-\s]*seats?\b", slug, re.I)
        if m_seats:
            specs["seats"] = m_seats.group(1)
    if "colour" not in specs:
        for col in ["white", "black", "silver", "grey", "gray", "red", "blue",
                    "green", "brown", "gold", "orange", "purple", "yellow", "beige"]:
            if re.search(r"(?:^|-)" + col + r"(?:-|$)", slug, re.I):
                specs["colour"] = _clean_colour(col)
                break
    known_brands = ["bmw", "mitsubishi", "toyota", "honda", "nissan", "audi",
                    "mercedes-benz", "mercedes", "volkswagen", "vw", "ford",
                    "chevrolet", "hyundai", "kia", "mazda", "subaru", "lexus",
                    "porsche", "volvo", "land-rover", "li-auto", "formula-leopard",
                    "byd", "geely", "chery", "haval", "changan", "nio", "xpeng"]
    if parts:
        for kb in sorted(known_brands, key=len, reverse=True):
            if slug.startswith(kb + "-"):
                if row.get("make") in (None, "", NOT_AVAILABLE):
                    row["make"] = _pretty_brand(kb)
                rest = slug[len(kb) + 1:]
                rest_parts = [p for p in rest.split("-") if p]
                if rest_parts and row.get("model") in (None, "", NOT_AVAILABLE):
                    model_tokens = []
                    for p in rest_parts:
                        if (re.fullmatch(r"(19|20)\d{2}", p) or "km" in p or p in ("at", "mt")
                                or re.fullmatch(r"\d{1,2}l", p) or re.fullmatch(r"\dwd", p) or p == "seats"):
                            break
                        model_tokens.append(p)
                    if model_tokens:
                        row["model"] = _pretty_model("-".join(model_tokens[:2]))
                break
    if row.get("title") in (None, "", NOT_AVAILABLE):
        t_parts = []
        yr_val = specs.get("year") or row.get("year")
        if yr_val not in (None, "", NOT_AVAILABLE):
            t_parts.append(str(yr_val))
        if row.get("make") not in (None, "", NOT_AVAILABLE):
            t_parts.append(str(row["make"]))
        if row.get("model") not in (None, "", NOT_AVAILABLE):
            t_parts.append(str(row["model"]))
        row["title"] = " ".join(t_parts) or NOT_AVAILABLE
    if row.get("description") in (None, "", NOT_AVAILABLE):
        meta_desc = row.get("meta_description")
        if meta_desc and meta_desc != NOT_AVAILABLE:
            row["description"] = f"<p>{meta_desc}</p>"
    if not row.get("image_urls"):
        html_str = str(soup)
        found = []
        for m in re.finditer(r"https?://[^\"'\s<>]+\.(?:jpg|jpeg|png|webp)(?:\?[^\"'\s<>]*)?", html_str, re.I):
            u = m.group(0).replace("&amp;", "&")
            if not any(w in u.lower() for w in BAD_IMAGE_WORDS):
                clean_u = u.split("?")[0]
                if clean_u not in found:
                    found.append(clean_u)
        row["image_urls"] = found[:30]
    return row


# ============================================================
# SITE 6: JAFTIM
# ============================================================
def parse_jaftim(soup, url):
    row = parse_generic(soup, url)
    specs = row.setdefault("specs", {})
    title = row.get("title") or ""
    text_all = visible_text(soup)
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if len(segments) >= 3 and segments[0].startswith("used-"):
        row["make"] = _pretty_brand(segments[0].replace("used-", ""))
        row["model"] = _pretty_model(segments[1])
    yr = extract_year(title)
    if yr:
        specs["year"] = yr
    m_cc = re.search(r"(\d{3,5})\s*cc\b", title, re.I)
    if m_cc:
        specs["engine_size_cc"] = m_cc.group(1)
    if re.search(r"\bdiesel\b", title, re.I):
        specs["fuel"] = "Diesel"
    elif re.search(r"\bpetrol\b|\bgasoline\b", title, re.I):
        specs["fuel"] = "Petrol"
    elif re.search(r"\bhybrid\b", title, re.I):
        specs["fuel"] = "Hybrid"
    if re.search(r"\bmanual\s+transmission\b|\bmanual\b", title, re.I):
        specs["transmission"] = "Manual"
    elif re.search(r"\bautomatic\s+transmission\b|\bautomatic\b", title, re.I):
        specs["transmission"] = "Automatic"
    if re.search(r"left[\s\-]?hand[\s\-]?drive", title, re.I):
        specs["steering"] = "Left Hand"
    elif re.search(r"right[\s\-]?hand[\s\-]?drive", title, re.I):
        specs["steering"] = "Right Hand"
    m_seats = re.search(r"(\d+)\s*seater\b", title, re.I) or re.search(r"(\d+)\s*seater\b", text_all, re.I)
    if m_seats:
        specs["seats"] = m_seats.group(1)
    if re.search(r"\bcoaster\b|\bbus\b", title, re.I):
        specs["body_type"] = "Bus"
    elif re.search(r"\btgx\b|\btruck\b", title, re.I):
        specs["body_type"] = "Truck"
    if not specs.get("chassis_number"):
        ch_m = re.search(r"Chassis\s*No\.?\s*([A-Z0-9\-]{6,})", text_all)
        if ch_m:
            specs["chassis_number"] = ch_m.group(1)
    if row.get("fob_price") in (None, NOT_AVAILABLE):
        product = find_vehicle_jsonld(soup)
        jf = jsonld_fields(product)
        if jf.get("fob_price"):
            row["fob_price"] = jf["fob_price"]
            row["currency"] = jf.get("currency") or "USD"
    if row.get("fob_price") in (None, NOT_AVAILABLE):
        for pat in [r"\bUSD\s*([\d,]+(?:\.\d+)?)", r"US\$\s*([\d,]+(?:\.\d+)?)", r"\$\s*([\d,]{4,}(?:\.\d+)?)"]:
            m = re.search(pat, text_all, re.I)
            if m:
                val = clean_number(m.group(1))
                if _is_reasonable_price(val):
                    row["fob_price"] = val
                    row["currency"] = "USD"
                    break
    if row.get("fob_price") in (None, NOT_AVAILABLE):
        for sel in ["div.price", "span.price", "div[class*='price']",
                    "div[class*='amount']", ".vehicle-price"]:
            el = soup.select_one(sel)
            if el:
                t = clean_text(el.get_text(" ", strip=True))
                if t:
                    val, cur = _extract_price_from_text(t, "USD")
                    if _is_reasonable_price(val):
                        row["fob_price"] = val
                        row["currency"] = cur
                        break
    features = []
    seen = set()

    def add_feature(t):
        t = clean_text(t).strip()
        if not t or len(t) > 60:
            return
        up = t.upper()
        if up in UI_FEATURE_WORDS or up in seen:
            return
        if "CAR INFORMATION" in up or "ADD YOUR" in up:
            return
        if re.match(r"^\d+\.\s*", t):
            return
        if "CHASSIS NO" in up or "FIND BEST" in up or "JAFTIM" in up:
            return
        seen.add(up)
        features.append(up)

    for sel in ["[class*='feature'] li", "[class*='equipment'] li", "[class*='option'] li",
                "[class*='accessor'] li", "ul.specs-list li", "ul.vehicle-features li"]:
        try:
            for li in soup.select(sel):
                add_feature(li.get_text(" ", strip=True))
        except Exception:
            pass
    if not features:
        feat_heading = soup.find(string=re.compile(r"^\s*Features\s*$", re.I))
        if feat_heading:
            parent = feat_heading.find_parent()
            if parent:
                for _ in range(3):
                    if parent and parent.find("li"):
                        break
                    if parent:
                        parent = parent.find_parent()
                if parent:
                    for li in parent.find_all("li"):
                        add_feature(li.get_text(" ", strip=True))
    if features:
        row["features"] = join_pipe(features[:60])
    for sel in ["div.product-description", "div.short-description", "div.overview",
                "div.description", "div.summary", "div[class*='description'][class*='short']"]:
        el = soup.select_one(sel)
        if el:
            desc_text = clean_text(el.get_text(" ", strip=True))
            if desc_text and len(desc_text) > 20 and "Find Best Quality" not in desc_text and "Chassis No" not in desc_text:
                row["description"] = f"<p>{desc_text}</p>"
                break
    imgs = row.get("image_urls") or []
    filtered = [u for u in imgs if not any(bad in u.lower() for bad in JAFTIM_BAD_IMAGES)]
    row["image_urls"] = _dedupe_images(filtered)
    row["specs"] = specs
    return row


# ============================================================
# SITE 7: KAIDEE
# ============================================================
def _parse_kaidee_specs_from_text(text):
    """Kaidee 'See more' expanded specs grid ko visible text se parse karo."""
    out = {}
    if not text:
        return out

    # Patterns: label on one line, value on next
    def grab(pattern):
        m = re.search(pattern, text, re.I)
        return clean_text(m.group(1)) if m else None

    val = grab(r"Year\s*\n?\s*(19[5-9]\d|20[0-2]\d)")
    if val:
        out["year"] = val

    val = grab(r"Body Type\s*\n?\s*([A-Za-z0-9 /+-]+)")
    if val:
        out["body_type"] = val.title()

    val = grab(r"Transmission\s*\n?\s*(AT|MT|Automatic|Manual|CVT)")
    if val:
        out["transmission"] = _map_trans(val)

    val = grab(r"Mileage\s*\n?\s*([\d,]+)\s*km")
    if val:
        out["mileage_km"] = clean_number(val)

    val = grab(r"Drive Type\s*\n?\s*(RWD|FWD|AWD|4WD|2WD|4x4)")
    if val:
        out["drivetrain"] = _map_drive(val)

    val = grab(r"Engine\s*\n?\s*([\d,]+)\s*cc")
    if val:
        out["engine_size_cc"] = clean_number(val)

    val = grab(r"Fuel\s*\n?\s*([A-Za-z]+)")
    if val:
        f = _map_fuel(val)
        if f != NOT_AVAILABLE:
            out["fuel"] = f

    val = grab(r"Doors\s*\n?\s*(\d+)")
    if val:
        out["doors"] = clean_number(val)

    val = grab(r"Seats\s*\n?\s*(\d+)")
    if val:
        out["seats"] = clean_number(val)

    val = grab(r"Color\s*\n?\s*([A-Za-z ]+)")
    if val:
        c = _clean_colour(val)
        if c != NOT_AVAILABLE:
            out["colour"] = c

    val = grab(r"Condition\s*\n?\s*(Used|New)")
    if val:
        out["condition"] = val.lower()

    return out


def _extract_kaidee_features(desc_raw):
    """Description se common features extract karo."""
    if not desc_raw:
        return []
    low = desc_raw.lower()
    features = []

    def add(up):
        if up not in features:
            features.append(up)

    if re.search(r"\bairbag\b|ถุงลม", low):
        add("AIRBAG")
    if re.search(r"\bdvd\b", low):
        add("DVD PLAYER")
    if re.search(r"\blcd\b|จอ\s*lcd", low):
        add("LCD SCREEN")
    if re.search(r"multifunction", low):
        add("MULTIFUNCTION STEERING")
    if re.search(r"เบาะไฟฟ้า|power seat", low):
        add("POWER SEAT")
    if re.search(r"เบาะหนัง|leather seat", low):
        add("LEATHER SEAT")
    if re.search(r"ไฟตัดหมอก|fog light", low):
        add("FOG LIGHTS")
    if re.search(r"บันไดข้าง|side step", low):
        add("SIDE STEPS")
    if re.search(r"เซนเซอร์ถอยหลัง|parking sensor|rear sensor", low):
        add("REAR PARKING SENSORS")
    if re.search(r"แอร์\s*auto|auto\s*a/?c", low):
        add("AUTO A/C")
    if re.search(r"เบรกมือไฟฟ้า|electric parking brake", low):
        add("ELECTRIC PARKING BRAKE")
    if re.search(r"กระจกมองข้างปรับไฟฟ้า|power mirror", low):
        add("POWER MIRRORS")
    if re.search(r"เซ็นทรัลล๊อก|central lock", low):
        add("CENTRAL LOCKING")
    if re.search(r"กล้องหลัง|back camera|reverse camera", low):
        add("BACK CAMERA")

    return features


def parse_kaidee(soup, url):
    row = {"specs": {}}
    specs = row["specs"]

    product = find_vehicle_jsonld(soup)
    jf = jsonld_fields(product)

    if jf.get("title"): row["title"] = jf["title"]
    if jf.get("make"): row["make"] = jf["make"]
    if jf.get("model"): row["model"] = jf["model"]
    if jf.get("fob_price"):
        row["fob_price"] = jf["fob_price"]
        row["currency"] = jf.get("currency") or "THB"
    if jf.get("condition"): row["condition"] = jf["condition"].lower()
    if jf.get("source_stock_id"): row["source_stock_id"] = jf["source_stock_id"]
    if jf.get("mileage_km"): specs["mileage_km"] = jf["mileage_km"]
    if jf.get("engine_size_cc"): specs["engine_size_cc"] = jf["engine_size_cc"]
    if jf.get("transmission"): specs["transmission"] = jf["transmission"]
    if jf.get("fuel"): specs["fuel"] = jf["fuel"]
    if jf.get("colour"): specs["colour"] = jf["colour"]
    if jf.get("year"): specs["year"] = jf["year"]
    if jf.get("body_type"): specs["body_type"] = jf["body_type"]
    if jf.get("drivetrain"): specs["drivetrain"] = jf["drivetrain"]
    if jf.get("seats"): specs["seats"] = jf["seats"]
    if jf.get("doors"): specs["doors"] = jf["doors"]

    desc_raw = jf.get("description_raw") or ""
    if desc_raw:
        desc_clean = re.sub(r"https?://\S+", "", desc_raw)
        desc_clean = re.sub(r"\s+", " ", desc_clean).strip()
        row["description"] = _text_to_html(desc_clean)

    # Step 1: Description-based fallback (loose)
    if desc_raw:
        yr_m = re.search(r"Year\.?\s*:\s*(\d{4})", desc_raw, re.I)
        if yr_m and "year" not in specs:
            specs["year"] = yr_m.group(1)
        eng_m = re.search(r"Engine\.?\s*:\s*([\d,]+)\s*(?:CC|cc)", desc_raw, re.I)
        if eng_m and "engine_size_cc" not in specs:
            specs["engine_size_cc"] = clean_number(eng_m.group(1))
        trans_m = re.search(r"Gearbox\s*:\s*([A-Za-z]+)", desc_raw, re.I)
        if trans_m and "transmission" not in specs:
            specs["transmission"] = _map_trans(trans_m.group(1))
        fuel_m = re.search(r"Type\.?\s*:\s*([^\n\.]+)", desc_raw, re.I)
        if fuel_m and "fuel" not in specs:
            fv = fuel_m.group(1).strip().lower()
            if "ดีเซล" in fv or "diesel" in fv:
                specs["fuel"] = "Diesel"
            elif "เบนซิน" in fv or "petrol" in fv or "gasoline" in fv:
                specs["fuel"] = "Petrol"
            elif "ไฮบริด" in fv or "hybrid" in fv:
                specs["fuel"] = "Hybrid"
        col_m = re.search(r"Color\.?\s*:\s*([^\n\.]+)", desc_raw, re.I)
        if col_m and "colour" not in specs:
            cv = col_m.group(1).strip()
            colour_map = {"ขาว": "White", "ดำ": "Black", "เทา": "Grey",
                          "เงิน": "Silver", "แดง": "Red", "น้ำเงิน": "Blue",
                          "ทอง": "Gold", "เขียว": "Green", "ส้ม": "Orange"}
            for thai, eng in colour_map.items():
                if thai in cv:
                    specs["colour"] = eng
                    break
            if "colour" not in specs:
                specs["colour"] = _clean_colour(cv)
        mil_m = re.search(r"Mileage\.?\s*:\s*([\d,]+)(?:,?\s*XXX)?\s*KM", desc_raw, re.I)
        if mil_m and "mileage_km" not in specs:
            raw_mil = mil_m.group(1).replace(",", "")
            if "XXX" in desc_raw[mil_m.start():mil_m.end()]:
                specs["mileage_km"] = raw_mil + "000"
            else:
                specs["mileage_km"] = raw_mil
        grade_m = re.search(r"Grade\.?\s*:\s*([^\n]+?)(?=\s*(?:Engine|Brand|Model|Type|Gearbox)\b|$)", desc_raw, re.I)
        if grade_m and "model_code" not in specs:
            g = clean_text(grade_m.group(1))
            if g and len(g) <= 50:
                specs["model_code"] = g

    # Step 2: Visible text (after 'See more' click) — overrides description
    text_all = visible_text(soup)
    dom_specs = _parse_kaidee_specs_from_text(text_all)
    for k, v in dom_specs.items():
        if k == "condition":
            row["condition"] = v
        else:
            specs[k] = v

    # Step 3: Breadcrumb body type fallback only if still missing
    if "body_type" not in specs:
        for script in soup.find_all("script", type="application/ld+json"):
            raw = script.string or ""
            if "BreadcrumbList" in raw:
                m = re.search(r'"position"\s*:\s*4\s*,\s*"name"\s*:\s*"([^"]+)"', raw)
                if m:
                    bt = clean_text(m.group(1))
                    if bt and bt not in ("หน้าแรก", "ยานพาหนะ", "รถยนต์", "Home", "Vehicles", "Cars"):
                        specs["body_type"] = bt
                break

    ogt = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else row.get("title", NOT_AVAILABLE)
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE

    if row.get("fob_price") in (None, NOT_AVAILABLE):
        pm = re.search(r"฿\s*([\d,]+)", meta_desc)
        if pm:
            val = clean_number(pm.group(1))
            if _is_reasonable_price(val):
                row["fob_price"] = val
                row["currency"] = "THB"

    if not row.get("title"):
        h1 = soup.find("h1")
        row["title"] = clean_text(h1.get_text(" ", strip=True)) if h1 else NOT_AVAILABLE

    if not row.get("source_stock_id"):
        m = re.search(r"/listing/(\d+)", urlparse(url).path)
        if m:
            row["source_stock_id"] = m.group(1)

    # Keep structured listing values, but make description disagreements visible.
    quality_notes = []
    desc_mileage = re.search(r"\bMileage\.?\s*:\s*([\d,]+)\s*KM\b", desc_raw, re.I)
    if desc_mileage and specs.get("mileage_km"):
        described = clean_number(desc_mileage.group(1))
        if described and str(described) != str(specs["mileage_km"]):
            quality_notes.append("Mileage conflict: structured=" + str(specs["mileage_km"]) + " km; description=" + str(described) + " km")
    desc_price = re.search(r"[฿$]\s*([\d,]+)", desc_raw)
    if desc_price and row.get("fob_price") not in (None, NOT_AVAILABLE):
        described = clean_number(desc_price.group(1))
        if described and str(described) != str(row["fob_price"]):
            quality_notes.append("Price conflict: structured=" + str(row["fob_price"]) + "; description=" + str(described))
    if quality_notes:
        row["data_quality_notes"] = " | ".join(quality_notes)

    # Features from description
    feats = _extract_kaidee_features(desc_raw)
    if feats:
        row["features"] = join_pipe(feats[:60])

    images = product.get("image") if isinstance(product, dict) else None
    if isinstance(images, str):
        images = [images]
    if isinstance(images, list):
        row["image_urls"] = _dedupe_images([i for i in images if isinstance(i, str)])
    else:
        row["image_urls"] = []

    row["country"] = "Thailand"
    row["specs"] = specs
    return row


# ============================================================
# GENERIC
# ============================================================
def parse_generic(soup, url):
    product = find_vehicle_jsonld(soup)
    jfields = jsonld_fields(product)
    row = {"specs": {}}
    specs = row["specs"]
    h1 = soup.find("h1")
    ogt = soup.find("meta", property="og:title")
    title = jfields.get("title") or (clean_text(h1.get_text(" ", strip=True)) if h1 else "")
    if not title and ogt and ogt.get("content"):
        title = clean_text(ogt.get("content"))
    if not title:
        st = soup.find("title")
        title = clean_text(st.get_text(" ", strip=True)) if st else NOT_AVAILABLE
    row["title"] = title
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else title
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE
    row["make"] = jfields.get("make")
    row["model"] = jfields.get("model")
    for k in ("year", "mileage_km", "engine_size_cc", "transmission", "fuel",
              "drivetrain", "steering", "body_type", "colour", "seats", "chassis_number", "doors"):
        if jfields.get(k):
            specs[k] = jfields[k]
    if jfields.get("condition"):
        row["condition"] = jfields["condition"].lower()
    row["fob_price"] = jfields.get("fob_price", NOT_AVAILABLE)
    row["currency"] = jfields.get("currency", NOT_AVAILABLE)
    if jfields.get("description_raw"):
        row["description"] = _text_to_html(jfields["description_raw"])
    elif meta_desc:
        row["description"] = f"<p>{meta_desc}</p>"
    else:
        row["description"] = NOT_AVAILABLE
    tp = extract_table_pairs_from_soup(soup)
    for k, v in tp.items():
        if k in ("stock id", "stock no", "stock no.", "stock number"):
            row.setdefault("source_stock_id", clean_text(v))
        elif k == "make" and not row.get("make"):
            row["make"] = _pretty_brand(v)
        elif k == "model" and not row.get("model"):
            row["model"] = _pretty_model(v)
        elif k == "model code" and "model_code" not in specs:
            specs["model_code"] = clean_text(v)
        elif k == "year" and "year" not in specs:
            yr = extract_year(v)
            if yr:
                specs["year"] = yr
        elif k == "mileage" and "mileage_km" not in specs:
            specs["mileage_km"] = normalize_mileage(v)
        elif k in ("engine", "engine size", "displacement", "cc") and "engine_size_cc" not in specs:
            specs["engine_size_cc"] = normalize_cc(v)
        elif k in ("engine code", "engine type") and "engine_code" not in specs:
            specs["engine_code"] = clean_text(v)
        elif k == "transmission" and "transmission" not in specs:
            specs["transmission"] = _map_trans(v)
        elif k in ("fuel", "fuel type") and "fuel" not in specs:
            f = _map_fuel(v)
            if f != NOT_AVAILABLE:
                specs["fuel"] = f
        elif k in ("drive", "drivetrain") and "drivetrain" not in specs:
            d = _map_drive(v)
            if d != NOT_AVAILABLE:
                specs["drivetrain"] = d
        elif k in ("steering", "steering type") and "steering" not in specs:
            s = _map_steering(v)
            if s != NOT_AVAILABLE:
                specs["steering"] = s
        elif k in ("body type", "body") and "body_type" not in specs:
            specs["body_type"] = clean_text(v)
        elif k in ("color", "colour") and "colour" not in specs:
            c = _clean_colour(v)
            if c != NOT_AVAILABLE:
                specs["colour"] = c
        elif k == "seats" and "seats" not in specs:
            specs["seats"] = clean_number(v)
        elif k == "doors" and "doors" not in specs:
            specs["doors"] = clean_number(v)
        elif k == "chassis" and "chassis_number" not in specs:
            ch = clean_text(v)
            if "*" not in ch and ch not in (":", "-", "", "no", "no."):
                specs["chassis_number"] = ch
        elif k in ("dimension", "dimensions") and "dimension" not in specs:
            specs["dimension"] = clean_text(v)
            dims = re.findall(r"\d+(?:\.\d+)?", v)
            if dims:
                specs.setdefault("body_length", dims[0])
                if len(dims) > 1: specs.setdefault("width", dims[1])
                if len(dims) > 2: specs.setdefault("height", dims[2])
        elif k == "m3" and "volume_m3" not in specs:
            specs["volume_m3"] = clean_number(v)
        elif k in ("weight", "curb weight") and "curb_weight_kg" not in specs:
            specs["curb_weight_kg"] = clean_number(v)
        elif k == "body length" and "body_length" not in specs:
            specs["body_length"] = clean_number(v)
        elif k in ("price", "fob price") and row["fob_price"] == NOT_AVAILABLE:
            pr, cur = _extract_price_from_text(v, row["currency"])
            if pr != NOT_AVAILABLE:
                row["fob_price"] = pr
                row["currency"] = cur
    features = []
    seen = set()
    for li in soup.select("li.active, li.checked, li.selected, [class*='feature'] li.active, [class*='equipment'] li.active"):
        t = clean_text(li.get_text(" ", strip=True))
        if t and len(t) <= 60 and t.upper() not in UI_FEATURE_WORDS:
            up = t.upper()
            if up not in seen:
                seen.add(up)
                features.append(up)
    row["features"] = join_pipe(features[:60]) if features else NOT_AVAILABLE
    image_urls = []
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        image_urls.append(og.get("content"))
    for img in soup.find_all("img"):
        for attr in ("data-src", "data-lazy-src", "data-original", "data-zoom-image", "src"):
            v = img.get(attr)
            if v and v.startswith("http") and not any(w in v.lower() for w in BAD_IMAGE_WORDS):
                if v not in image_urls:
                    image_urls.append(v)
    row["image_urls"] = _dedupe_images(image_urls)
    row["specs"] = specs
    return row


# ============================================================
# URL HELPERS
# ============================================================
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
        r"/listing/\d+",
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


def make_model_from_url(url):
    path = urlparse(url).path
    segments = [s for s in path.strip("/").split("/") if s]
    if "for-sale" in segments:
        idx = segments.index("for-sale")
        if idx + 1 < len(segments):
            parts = segments[idx + 1].split("-")
            if len(parts) >= 2:
                return _pretty_brand(parts[0]), _pretty_model(parts[1])
    if "products" in segments:
        idx = segments.index("products")
        if idx + 1 < len(segments):
            parts = segments[idx + 1].split("-")
            if len(parts) >= 2:
                return _pretty_brand(parts[0]), _pretty_model(parts[1])
    if "Auto" in segments:
        idx = segments.index("Auto")
        if idx + 3 < len(segments):
            return _pretty_brand(segments[idx + 2]), _pretty_model(segments[idx + 3])
    if "used-cars" in segments:
        idx = segments.index("used-cars")
        if idx + 2 < len(segments):
            return _pretty_brand(segments[idx + 1]), _pretty_model(segments[idx + 2])
    if any(s.startswith("used-") for s in segments):
        for i, seg in enumerate(segments):
            if seg.startswith("used-") and i + 1 < len(segments):
                return _pretty_brand(seg.replace("used-", "")), _pretty_model(segments[i + 1].replace("-", " "))
    if len(segments) >= 2:
        return _pretty_brand(segments[0]), _pretty_model(segments[1])
    return None, None


# ============================================================
# AI
# ============================================================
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
            row["description"] = ai["description"]
    except Exception:
        pass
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
    elif "guazi.com" in netloc:
        parsed = parse_guazi(soup, url)
    elif "jaftim.com" in netloc:
        parsed = parse_jaftim(soup, url)
    elif "kaidee.com" in netloc:
        parsed = parse_kaidee(soup, url)
    else:
        parsed = parse_generic(soup, url)

    if parsed.get("skip"):
        return None, []

    specs = parsed.get("specs") or {}
    image_urls = _dedupe_images(parsed.get("image_urls") or [])

    title = _na_if_empty(parsed.get("title"))
    make = _na_if_empty(parsed.get("make"))
    model = _na_if_empty(parsed.get("model"))

    if make == NOT_AVAILABLE or model == NOT_AVAILABLE:
        url_make, url_model = make_model_from_url(url)
        if make == NOT_AVAILABLE and url_make:
            make = url_make
        if model == NOT_AVAILABLE and url_model:
            model = url_model

    desc_raw = parsed.get("description") or ""
    desc_plain = BeautifulSoup(str(desc_raw), "lxml").get_text(" ", strip=True) if desc_raw and desc_raw != NOT_AVAILABLE else ""

    combined_for_cat = " ".join([
        title, desc_plain, str(specs.get("body_type", "")),
        " ".join(str(v) for v in specs.values() if v),
    ])
    if re.search(r"\bpickup\b|\bpick-up\b|กระบะ", combined_for_cat, re.I):
        category_raw = "cars"
    elif specs.get("operating_hours"):
        category_raw = "machinery"
    elif re.search(r"\bHours\b", desc_plain, re.I):
        category_raw = "machinery"
    else:
        category_raw = classify_listing_category(combined_for_cat, specs.get("body_type"))

    path_lower = urlparse(url).path.lower()
    url_condition = NOT_AVAILABLE
    if "/used-cars/" in path_lower or "/used-cars" in path_lower:
        url_condition = "used"
    elif "/new-cars/" in path_lower or "/brand-new/" in path_lower:
        url_condition = "new"
    elif re.search(r"/used-[a-z]", path_lower):
        url_condition = "used"

    condition_raw = parsed.get("condition")
    if not condition_raw or condition_raw == NOT_AVAILABLE:
        condition_raw = url_condition
    if not condition_raw or condition_raw == NOT_AVAILABLE:
        combined_nu = " ".join([title, parsed.get("meta_title") or "",
                                parsed.get("meta_description") or "", desc_plain])
        condition_raw = explicit_new_used(combined_nu)
    if not condition_raw or condition_raw == NOT_AVAILABLE:
        page_low = (visible_text(soup) or "").lower()
        page_low_clean = re.sub(
            r"trusted\s+global\s+used\s+cars?\s+dealer|used\s+cars?\s+for\s+sale|used\s+cars?\s+exporter|global\s+used\s+cars?",
            " ", page_low,
        )
        if re.search(r"\bused\s+car\b", page_low_clean) or re.search(r"condition\s*[:\-]?\s*used\b", page_low_clean):
            condition_raw = "used"
        elif re.search(r"\bbrand\s+new\b", page_low_clean) and not re.search(r"brand\s+new\s+trim", page_low_clean):
            condition_raw = "new"

    if make != NOT_AVAILABLE:
        make = _pretty_brand(make)
    if model != NOT_AVAILABLE:
        model = _pretty_model(model)

    row = {c: NOT_AVAILABLE for c in CSV_COLUMNS}
    row.update({
        "admin_stock_id": "",
        "stock_owner": "",
        "source_stock_id": _na_if_empty(parsed.get("source_stock_id") or source_stock_id_from_url(url)),
        "source_url": url,
        "category": _pretty_category(category_raw),
        "condition": _pretty_condition(condition_raw),
        "title": title,
        "make": make,
        "model": model,
        "model_code": _na_if_empty(specs.get("model_code")),
        "year": _na_if_empty(specs.get("year")),
        "fob_price": _na_if_empty(parsed.get("fob_price")),
        "currency": _na_if_empty(parsed.get("currency")),
        "mileage_km": _na_if_empty(specs.get("mileage_km")),
        "operating_hours": _na_if_empty(specs.get("operating_hours")),
        "engine_size_cc": _na_if_empty(specs.get("engine_size_cc")),
        "engine_code": _na_if_empty(specs.get("engine_code")),
        "engine_number": _na_if_empty(specs.get("engine_number")),
        "chassis_number": _na_if_empty(specs.get("chassis_number")),
        "transmission": _na_if_empty(specs.get("transmission")),
        "fuel": _na_if_empty(specs.get("fuel")),
        "drivetrain": _na_if_empty(specs.get("drivetrain")),
        "steering": _na_if_empty(specs.get("steering")),
        "body_type": _na_if_empty(specs.get("body_type")),
        "body_length": _na_if_empty(specs.get("body_length")),
        "dimension": _na_if_empty(specs.get("dimension")),
        "width": _na_if_empty(specs.get("width")),
        "height": _na_if_empty(specs.get("height")),
        "volume_m3": _na_if_empty(specs.get("volume_m3")),
        "horsepower": _na_if_empty(specs.get("horsepower")),
        "torque": _na_if_empty(specs.get("torque")),
        "wheelbase": _na_if_empty(specs.get("wheelbase")),
        "curb_weight_kg": _na_if_empty(specs.get("curb_weight_kg")),
        "fuel_tank_l": _na_if_empty(specs.get("fuel_tank_l")),
        "gear_count": _na_if_empty(specs.get("gear_count")),
        "gear_type": _na_if_empty(specs.get("gear_type")),
        "manufacture_date": _na_if_empty(specs.get("manufacture_date")),
        "first_registration_date": _na_if_empty(specs.get("first_registration_date")),
        "grade": _na_if_empty(specs.get("grade")),
        "location": _na_if_empty(parsed.get("location") or specs.get("location")),
        "data_quality_notes": _na_if_empty(parsed.get("data_quality_notes")),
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

    row = apply_ai_if_enabled(row, config)
    return row, image_urls
