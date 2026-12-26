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


# ============================================================
# Helpers
# ============================================================
def visible_text(soup):
    """Script/style/noscript hata kar visible text return karta hai."""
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
        "unknown", "n/a/na", "not specified",
    ):
        return NOT_AVAILABLE
    return val


def _pretty_brand(value):
    key = clean_text(value).lower().replace("_", " ")
    mapping = {
        "toyota": "Toyota",
        "honda": "Honda",
        "nissan": "Nissan",
        "suzuki": "Suzuki",
        "isuzu": "Isuzu",
        "ford": "Ford",
        "mercedes-benz": "Mercedes-Benz",
        "mercedes benz": "Mercedes-Benz",
        "hyundai": "Hyundai",
        "volvo": "Volvo",
        "kubota": "Kubota",
        "jcb": "JCB",
        "sakai": "Sakai",
        "man": "MAN",
        "mitsubishi": "Mitsubishi",
        "mazda": "Mazda",
        "bmw": "BMW",
        "scania": "Scania",
        "hino": "Hino",
        "bobcat": "Bobcat",
        "land rover": "Land Rover",
        "land-rover": "Land Rover",
        "li auto": "Li Auto",
        "li-auto": "Li Auto",
        "formula leopard": "Formula Leopard",
    }
    if key in mapping:
        return mapping[key]
    return clean_text(value).title()


def _pretty_model(value):
    slug = clean_text(value).lower().replace("_", "-")
    mapping = {
        "c-hr": "C-HR",
        "4runner": "4Runner",
        "santa-fe": "Santa Fe",
        "step-wgn": "Step WGN",
        "vellfire": "Vellfire",
        "c-class": "C-Class",
        "jcb-others": "JCB Others",
        "kubota-others": "Kubota Others",
        "volvo-others": "Volvo Others",
        "excavator": "Excavator",
        "d-max": "D-MAX",
        "glc300": "GLC300",
        "ranger": "Ranger",
        "carry": "Carry",
        "hilux": "Hilux",
        "fortuner": "Fortuner",
        "coaster": "Coaster",
        "pajero": "Pajero",
        "x1": "X1",
        "l6": "L6",
        "titanium-7": "Titanium 7",
        "skyline": "Skyline",
        "aqua": "Aqua",
        "ractis": "Ractis",
        "probox": "Probox",
        "ts-30": "TS-30",
        "kx015-4": "KX015-4",
        "r440": "R440",
        "discovery-4": "Discovery 4",
        "tgx-26-500": "TGX 26.500",
    }
    if slug in mapping:
        return mapping[slug]
    # keep numbers/short codes uppercase-ish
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
    if "electric" in v:
        return "Electric"
    if "lpg" in v:
        return "LPG"
    if "cng" in v:
        return "CNG"
    res = normalize_fuel(val)
    return res or NOT_AVAILABLE


def _clean_colour(val):
    val = clean_text(val)
    if not val or val.lower() in ("-", "n/a", "unknown", "not available"):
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
            return clean_number(m.group(1)), cur
    return NOT_AVAILABLE, default_currency


def parse_lines_pairs(lines, labels):
    """Lines me se label/value pairs nikalta hai (2-column table cells ke liye)."""
    label_map = {l.lower().rstrip(":"): l for l in labels}
    labels_sorted = sorted(labels, key=len, reverse=True)
    pairs = {}
    i = 0
    n = len(lines)
    while i < n:
        line = clean_text(lines[i])
        if not line:
            i += 1
            continue
        low = line.lower().rstrip(":").strip()
        matched = None
        value = ""

        if low in label_map:
            matched = label_map[low]
        else:
            for l in labels_sorted:
                ll = l.lower()
                if low.startswith(ll + ":") or low.startswith(ll + " "):
                    matched = l
                    value = line[len(l):].strip(" :-\t")
                    break

        if matched:
            if not value and i + 1 < n:
                nxt = clean_text(lines[i + 1])
                nxt_low = nxt.lower().rstrip(":").strip()
                is_label = nxt_low in label_map or any(
                    nxt_low.startswith(l.lower() + ":") or nxt_low.startswith(l.lower() + " ")
                    for l in labels_sorted
                )
                if not is_label and nxt:
                    value = nxt
                    i += 1
            if matched not in pairs and value:
                pairs[matched] = clean_text(value)
        i += 1
    return pairs


def extract_table_pairs_from_soup(soup):
    """Generic table/li pairs (jiya jaftim/generic ke liye)."""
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

    year = product.get("productionDate") or product.get("modelDate")
    if year:
        fields["year"] = extract_year(year)

    mileage = product.get("mileageFromOdometer")
    if isinstance(mileage, dict) and mileage.get("value"):
        fields["mileage_km"] = normalize_mileage(mileage.get("value"))
    elif mileage:
        fields["mileage_km"] = normalize_mileage(mileage)

    fields["body_type"] = clean_text(product.get("bodyType")) or None
    fields["colour"] = _clean_colour(product.get("color")) if product.get("color") else None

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
    text_all = visible_text(soup)
    lines = [clean_text(x) for x in text_all.splitlines() if clean_text(x)]
    row = {"specs": {}}
    specs = row["specs"]

    # Stock ID
    m = re.search(r"Stock\s*Id\s*[:\-]?\s*([A-Z0-9]+)", text_all, re.I)
    if not m:
        m = re.search(r"/used-cars/[^/]+/[^/]+/([A-Za-z0-9-]+)", urlparse(url).path)
    if m:
        row["source_stock_id"] = m.group(1)

    # Title & Meta Title
    h1 = soup.find("h1")
    title = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    ogt = soup.find("meta", property="og:title")
    og_title = clean_text(ogt.get("content")) if ogt and ogt.get("content") else ""
    meta_title = og_title
    if not meta_title or meta_title.strip().lower() == "sbt":
        stitle = soup.find("title")
        meta_title = clean_text(stitle.get_text(" ", strip=True)) if stitle else f"{title} | SBT Japan"
    if not title:
        title = re.sub(r"^SBT\s*", "", meta_title) or NOT_AVAILABLE
    row["title"] = title
    row["meta_title"] = meta_title

    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc_tag.get("content")) if meta_desc_tag and meta_desc_tag.get("content") else NOT_AVAILABLE

    # Make/Model from URL (/used-cars/make/model/stock)
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if "used-cars" in segments:
        idx = segments.index("used-cars")
        if idx + 1 < len(segments):
            row["make"] = _pretty_brand(segments[idx + 1])
        if idx + 2 < len(segments):
            row["model"] = _pretty_model(segments[idx + 2])

    # Header block for price/icons
    header = text_all.split("Vehicle Details")[0] if "Vehicle Details" in text_all else text_all[:4000]

    # Price: SBT primary is JPY in Vehicle Price block
    price = NOT_AVAILABLE
    currency = "JPY"
    pm = re.search(r"Vehicle\s*Price\s*(Ask|JPY\s*[\d,]+|US\$\s*[\d,]+|\$\s*[\d,]+)", header, re.I)
    if pm:
        val = clean_text(pm.group(1))
        if val.lower() == "ask":
            price = NOT_AVAILABLE
        else:
            price, currency = _extract_price_from_text(val, "JPY")
    else:
        pm2 = re.search(r"(JPY\s*[\d,]+|US\$\s*[\d,]+)", header, re.I)
        if pm2:
            price, currency = _extract_price_from_text(pm2.group(1), "JPY")
    row["fob_price"] = price
    row["currency"] = currency if currency != NOT_AVAILABLE else "JPY"

    # Icon row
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

    # Vehicle Details block
    vd_m = re.search(r"Vehicle\s+Details\s*(.*?)(?:Specifications|Car Options)", text_all, re.S | re.I)
    if vd_m:
        vd_lines = [clean_text(x) for x in vd_m.group(1).splitlines() if clean_text(x)]
        vd_pairs = parse_lines_pairs(vd_lines, ["Make", "Model", "Body color", "Body Type", "Doors", "Seats"])
        vd_low = {k.lower(): v for k, v in vd_pairs.items()}
        if vd_low.get("make"):
            row["make"] = _pretty_brand(vd_low["make"])
        if vd_low.get("model"):
            specs["model_code"] = vd_low["model"]
            # model name already from URL
        if vd_low.get("body color"):
            specs["colour"] = _clean_colour(vd_low["body color"])
        if vd_low.get("body type"):
            specs["body_type"] = clean_text(vd_low["body type"])
        if vd_low.get("doors"):
            specs["doors"] = clean_number(vd_low["doors"])
        if vd_low.get("seats"):
            specs["seats"] = clean_number(vd_low["seats"])

    # Specifications block
    sp_m = re.search(r"Specifications\s*(.*?)(?:Car Options)", text_all, re.S | re.I)
    if sp_m:
        sp_lines = [clean_text(x) for x in sp_m.group(1).splitlines() if clean_text(x)]
        sp_pairs = parse_lines_pairs(
            sp_lines,
            ["Dimension", "M3", "Vehicle Weight", "Gross Vehicle Weight", "Max Loading Capacity"],
        )
        sp_low = {k.lower(): v for k, v in sp_pairs.items()}
        if sp_low.get("dimension"):
            dim_val = sp_low["dimension"]
            m_len = re.search(r"(\d+(?:\.\d+)?)", dim_val)
            if m_len:
                specs["body_length"] = clean_number(m_len.group(1))
        if sp_low.get("m3"):
            m3v = clean_number(sp_low["m3"])
            if m3v:
                specs["dimension"] = m3v

    # Subheader year/bodytype if missing
    sub_m = re.search(r"\b([A-Z0-9-]+)\s+(20\d{2})\s+([A-Za-z ]+)", header)
    if sub_m:
        if "year" not in specs:
            specs["year"] = sub_m.group(2)
        if "body_type" not in specs:
            bt = clean_text(sub_m.group(3))
            if bt and len(bt) < 30:
                specs["body_type"] = bt

    # Engine fallback from title (e.g. 4.0L V6)
    if not specs.get("engine_size_cc"):
        ml = re.search(r"(\d+(?:\.\d+)?)\s*L\b", title, re.I)
        if ml:
            specs["engine_size_cc"] = str(int(round(float(ml.group(1)) * 1000)))

    # Country from Inventory location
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

    # Features: active options only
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

    # Restrict to Car Options DOM section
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

    # Remarks -> description (only Remarks block, no huge page text)
    remarks_text = ""
    rem_m = re.search(
        r"Remarks\s*\n(.*?)(?=High\s+quality\s+is\s+our\s+pride|Certified\s+by\s+28-points|600\+\s+expert\s+staff|6,000\+\s+global|Reviews|SBT\s+offers|$)",
        text_all, re.S | re.I,
    )
    if rem_m:
        remarks_text = clean_text(rem_m.group(1))
        remarks_text = re.sub(r"I want to receive special promotions.*", "", remarks_text, flags=re.I).strip()
        remarks_text = re.sub(r"High quality is our pride.*", "", remarks_text, flags=re.I).strip()
        if remarks_text.lower() in ("", "sbt jpy 1.0k discount", "sbt jpy 2.0k discount"):
            remarks_text = ""
    row["description"] = f"<p>{remarks_text}</p>" if remarks_text else NOT_AVAILABLE

    # Images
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
            image_urls.append(u)
    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# SITE 2: BE FORWARD
# ============================================================
def parse_beforward(soup, url):
    text_all = visible_text(soup)
    row = {"specs": {}}
    specs = row["specs"]

    # Header before SPECS
    header = text_all.split("SPECS")[0] if "SPECS" in text_all else text_all[:4000]

    # Title & Meta
    ogt = soup.find("meta", property="og:title")
    og_title = clean_text(ogt.get("content")) if ogt and ogt.get("content") else ""
    meta_title = og_title
    title = re.sub(r"^BE\s*FORWARD\s*:\s*", "", og_title, flags=re.I).strip() if og_title else ""
    if not title:
        h1 = soup.find("h1")
        title = clean_text(h1.get_text(" ", strip=True)) if h1 else NOT_AVAILABLE
    row["title"] = title
    row["meta_title"] = meta_title or title
    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    row["meta_description"] = clean_text(meta_desc_tag.get("content")) if meta_desc_tag and meta_desc_tag.get("content") else NOT_AVAILABLE

    # Price from header
    price = NOT_AVAILABLE
    pm = re.search(r"(?:US\$|USD|\$)\s*([\d,]+(?:\.\d+)?)", header, re.I)
    if pm:
        price = clean_number(pm.group(1))
    row["fob_price"] = price
    row["currency"] = "USD"

    # Specs block
    specs_block = ""
    sp_m = re.search(r"SPECS\s*(.*?)(?=Remarks|FEATURES|STEP\s*1|SHIPPING\s*DESTINATION|GET\s+A\s+PRICE\s+QUOTE|$)", text_all, re.S | re.I)
    if sp_m:
        specs_block = sp_m.group(1)
    specs_lines = [clean_text(x) for x in specs_block.splitlines() if clean_text(x)]

    labels = [
        "Ref No.", "Chassis", "Model Code", "Transmission", "Mileage", "Year",
        "Engine", "Fuel", "Drive", "Steering", "Ext. Color", "Seats", "Doors",
        "Dimension", "M3", "Location", "Registration Year", "Sub Ref No.",
        "VehicleClass", "Body Type", "Color", "Weight",
    ]
    pairs = parse_lines_pairs(specs_lines, labels)
    low = {k.lower(): v for k, v in pairs.items()}

    # Source stock id
    stock_id = low.get("ref no.") or None
    if not stock_id:
        hm = re.search(r"(?:Stock\s*No\.?|Ref\s*No\.?)\s*([A-Z0-9-]+)", header, re.I)
        if hm:
            stock_id = hm.group(1)
    row["source_stock_id"] = stock_id or NOT_AVAILABLE

    # Specs mapping
    if low.get("mileage"):
        specs["mileage_km"] = normalize_mileage(low["mileage"])
    if low.get("year"):
        specs["year"] = extract_year(low["year"])
    if low.get("registration year"):
        specs.setdefault("year", extract_year(low["registration year"]))
    if low.get("engine"):
        specs["engine_size_cc"] = normalize_cc(low["engine"])
    if low.get("fuel"):
        specs["fuel"] = _map_fuel(low["fuel"])
    if low.get("drive"):
        specs["drivetrain"] = _map_drive(low["drive"])
    if low.get("steering"):
        specs["steering"] = _map_steering(low["steering"])
    if low.get("ext. color") or low.get("color"):
        specs["colour"] = _clean_colour(low.get("ext. color") or low.get("color"))
    if low.get("seats"):
        specs["seats"] = clean_number(low["seats"])
    if low.get("doors"):
        specs["doors"] = clean_number(low["doors"])
    if low.get("dimension"):
        ml = re.search(r"(\d+(?:\.\d+)?)", low["dimension"])
        if ml:
            specs["body_length"] = clean_number(ml.group(1))
    if low.get("m3"):
        m3v = clean_number(low["m3"])
        if m3v:
            specs["dimension"] = m3v
    if low.get("model code"):
        specs["model_code"] = clean_text(low["model code"])
    if low.get("chassis"):
        ch = clean_text(low["chassis"])
        if ch not in ("-", "", "Not Available"):
            specs["chassis_number"] = ch
    if low.get("transmission"):
        specs["transmission"] = _map_trans(low["transmission"])
    if low.get("vehicleclass") or low.get("body type"):
        vc = clean_text(low.get("vehicleclass") or low.get("body type"))
        if re.search(r"\b(SUV|Hatchback|Sedan|Van|Coupe|Truck|Pickup|Wagon|Bus|Machinery|Excavator|Loader|Tractor)\b", vc, re.I):
            specs["body_type"] = vc

    # Location -> country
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

    # Make/Model from URL
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if len(segments) >= 2:
        row["make"] = _pretty_brand(segments[0])
        row["model"] = _pretty_model(segments[1])

    # Features (active orange)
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

    # Remarks -> description
    remarks = ""
    rm = re.search(r"Remarks\s*\n(.*?)(?=STEP\s*1|SHIPPING\s*DESTINATION|GET\s+A\s+PRICE\s+QUOTE|$)", text_all, re.S | re.I)
    if rm:
        remarks = clean_text(rm.group(1))
        remarks = re.sub(r"Learn more about free quality check", "", remarks, flags=re.I).strip()
        remarks = re.sub(r"Get\s+discount.*", "", remarks, flags=re.I).strip()
    row["description"] = f"<p>{remarks}</p>" if remarks else NOT_AVAILABLE

    # Images (now stock_id valid)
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
    text_all = visible_text(soup)
    row = {"specs": {}}
    specs = row["specs"]

    header = text_all.split("GENERAL CHARACTERISTICS")[0] if "GENERAL CHARACTERISTICS" in text_all else text_all[:4000]

    # Stock ID
    m = re.search(r"STOCK\s*NO\.?\s*(\d+)", header, re.I)
    if m:
        row["source_stock_id"] = m.group(1)

    # Title
    h1 = soup.find("h1")
    title = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not title:
        tm = re.search(r"STOCK\s*NO\.?\s*\d+\s*\n\s*([^\n]+)", header, re.I)
        title = clean_text(tm.group(1)) if tm else NOT_AVAILABLE
    row["title"] = title

    # Meta
    ogt = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else title
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE
    row["description"] = f"<p>{meta_desc}</p>" if meta_desc else NOT_AVAILABLE

    # Price (only Price $, not Fob charge/total)
    pm = re.search(r"\bPrice\s*[:\-]?\s*\$\s*([\d,]+(?:\.\d+)?)", header, re.I)
    if pm:
        row["fob_price"] = clean_number(pm.group(1))
    else:
        row["fob_price"] = NOT_AVAILABLE
    row["currency"] = "USD"

    # General Characteristics block
    gm = re.search(r"GENERAL\s+CHARACTERISTICS\s*(.*?)(?:CONDITION\s+OF|AIR\s+BAGS|OPTIONS\s+OF)", text_all, re.S | re.I)
    block = gm.group(1) if gm else ""
    block_lines = [clean_text(x) for x in block.splitlines() if clean_text(x)]
    labels = [
        "First registration", "Manufacture date", "Engine type", "Transmission",
        "Fuel", "Capacity", "Color", "Chassis No", "Type", "Displacement",
        "Turbo", "Drive", "Steering Wheel", "Mileage", "Vehicle Type", "Grade",
    ]
    pairs = parse_lines_pairs(block_lines, labels)
    low = {k.lower(): v for k, v in pairs.items()}

    # Year
    if low.get("first registration"):
        yr = extract_year(low["first registration"])
        if yr:
            specs["year"] = yr
    if "year" not in specs and meta_desc:
        yr = extract_year(meta_desc)
        if yr:
            specs["year"] = yr

    # Engine type -> engine_number
    if low.get("engine type"):
        specs["engine_number"] = clean_text(low["engine type"])

    # Type -> model_code
    if low.get("type"):
        specs["model_code"] = clean_text(low["type"])

    # Transmission
    if low.get("transmission"):
        specs["transmission"] = _map_trans(low["transmission"])

    # Fuel
    if low.get("fuel"):
        specs["fuel"] = _map_fuel(low["fuel"])

    # Capacity -> seats
    if low.get("capacity"):
        m_seat = re.search(r"(\d+)", low["capacity"])
        if m_seat:
            specs["seats"] = m_seat.group(1)

    # Color
    if low.get("color"):
        specs["colour"] = _clean_colour(low["color"])

    # Chassis No (masked -> Not Available)
    if low.get("chassis no"):
        ch = clean_text(low["chassis no"])
        if "*" not in ch and ch not in (":", "-", ""):
            specs["chassis_number"] = ch

    # Displacement
    if low.get("displacement"):
        disp = clean_number(low["displacement"])
        if disp and int(float(disp)) > 0:
            specs["engine_size_cc"] = str(int(float(disp)))

    # Drive
    if low.get("drive"):
        specs["drivetrain"] = _map_drive(low["drive"])

    # Steering Wheel
    if low.get("steering wheel"):
        specs["steering"] = _map_steering(low["steering wheel"])

    # Mileage
    if low.get("mileage"):
        mv = clean_text(low["mileage"])
        if re.search(r"thr|hour", mv, re.I):
            pass
        else:
            mm = re.search(r"([\d,]+)\s*km", mv, re.I)
            if mm:
                specs["mileage_km"] = clean_number(mm.group(1))
            elif re.match(r"^[\d,]+$", mv):
                specs["mileage_km"] = clean_number(mv)
            else:
                # maybe "104000km / 64622 miles"
                mm2 = re.search(r"([\d,]+)", mv)
                if mm2 and "mile" not in mv.lower():
                    specs["mileage_km"] = clean_number(mm2.group(1))

    # Vehicle Type -> body_type
    if low.get("vehicle type"):
        vt = clean_text(low["vehicle type"])
        specs["body_type"] = vt.title() if vt.islower() else vt

    # Condition -> new_or_used
    if low.get("condition") or re.search(r"CONDITION\s+OF.*?\n\s*used", text_all, re.I | re.S):
        cond_val = low.get("condition") or "used"
        nu = explicit_new_used(cond_val)
        if nu != NOT_AVAILABLE:
            row["new_or_used"] = nu
    # Direct "Condition used" line
    cm = re.search(r"Condition\s*\n?\s*(used|new)", text_all, re.I)
    if cm:
        row["new_or_used"] = explicit_new_used(cm.group(1))

    # Features: Special Notes + OPTIONS line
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

    # Make/Model from URL /Auto/<id>/<Make>/<Model>/
    segments = [s for s in urlparse(url).path.strip("/").split("/") if s]
    if "Auto" in segments:
        idx = segments.index("Auto")
        if idx + 2 < len(segments):
            row["make"] = _pretty_brand(segments[idx + 2])
        if idx + 3 < len(segments):
            row["model"] = _pretty_model(segments[idx + 3])

    row["country"] = "Japan"

    # Images (main folder only)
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
# SITE 4: ONE2CAR
# ============================================================
def parse_one2car(soup, url):
    text_all = visible_text(soup)
    row = {"specs": {}}
    specs = row["specs"]

    # Stock ID from URL
    m = re.search(r"/(\d{6,})", url)
    if m:
        row["source_stock_id"] = m.group(1)

    # Title
    h1 = soup.find("h1")
    title = clean_text(h1.get_text(" ", strip=True)) if h1 else NOT_AVAILABLE
    if title == NOT_AVAILABLE:
        ogt = soup.find("meta", property="og:title")
        if ogt and ogt.get("content"):
            title = clean_text(ogt.get("content"))
    row["title"] = title

    # Meta
    ogt = soup.find("meta", property="og:title")
    row["meta_title"] = clean_text(ogt.get("content")) if ogt and ogt.get("content") else title
    mdesc = soup.find("meta", attrs={"name": "description"})
    meta_desc = clean_text(mdesc.get("content")) if mdesc and mdesc.get("content") else ""
    row["meta_description"] = meta_desc or NOT_AVAILABLE

    # Description: longest description div or meta desc
    desc_html = ""
    candidates = []
    for div in soup.find_all(["div", "section"], class_=re.compile(r"description|detail|showmore|content|remark|seller", re.I)):
        txt = clean_text(div.get_text(" ", strip=True))
        if len(txt) > 80 and ("ราคา" in txt or "รถ" in txt or len(txt) > 200):
            candidates.append((len(txt), div))
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        chosen = candidates[0][1]
        dsoup = BeautifulSoup(chosen.decode_contents(), "lxml")
        for a in dsoup.find_all("a"):
            a.replace_with(a.get_text(" ", strip=True))
        for tag in dsoup(["script", "style", "iframe", "img"]):
            tag.decompose()
        desc_html = "".join(str(x) for x in dsoup.contents).strip()
    if not desc_html and meta_desc:
        desc_html = f"<p>{meta_desc}</p>"
    row["description"] = desc_html or NOT_AVAILABLE
    desc_plain = BeautifulSoup(desc_html, "lxml").get_text(" ", strip=True) if desc_html else ""

    # Make/Model from title
    brands = [
        "Mercedes-Benz", "Mercedes Benz", "Suzuki", "Isuzu", "Ford", "Toyota",
        "Honda", "Nissan", "Mitsubishi", "Mazda", "Hyundai", "BMW", "MG",
        "Aion", "Volvo", "Audi", "Lexus", "Kia", "Chevrolet", "Subaru",
    ]
    found_brand = None
    for b in brands:
        if re.search(r"\b" + re.escape(b) + r"\b", title, re.I):
            found_brand = b
            break
    if found_brand:
        row["make"] = _pretty_brand(found_brand)
        after = re.sub(r"^\s*\d{4}\s+", "", title)
        after = re.sub(r"^\s*" + re.escape(found_brand) + r"\s*", "", after, flags=re.I)
        model_token = after.split()[0] if after.split() else ""
        if model_token:
            specs["model"] = clean_text(model_token).upper() if len(model_token) <= 4 else _pretty_model(model_token)
    # model from specs handled in build? set row model
    if specs.get("model"):
        row["model"] = specs.pop("model")

    # Year from title
    yr = extract_year(title)
    if yr:
        specs["year"] = yr

    # Price: prefer description ราคา ... บาท, then JSON-LD, then text
    price = NOT_AVAILABLE
    currency = "THB"
    mp = re.search(r"ราคา\s*([\d,]+)\s*บาท", desc_plain, re.I)
    if mp:
        price = clean_number(mp.group(1))
    if price == NOT_AVAILABLE:
        product = find_vehicle_jsonld(soup)
        jf = jsonld_fields(product)
        if jf.get("fob_price"):
            price = jf["fob_price"]
    if price == NOT_AVAILABLE:
        mp2 = re.search(r"ราคา\s*([\d,]+)|฿\s*([\d,]+)|([\d,]{5,})\s*บาท", text_all, re.I)
        if mp2:
            val = next((g for g in mp2.groups() if g), None)
            if val:
                price = clean_number(val)
    row["fob_price"] = price
    row["currency"] = currency

    # Specs from title/description
    # Engine
    eng_desc = re.search(r"([\d,]+)\s*ซีซี", desc_plain)
    if eng_desc:
        specs["engine_size_cc"] = clean_number(eng_desc.group(1))
    else:
        ml = re.search(r"(\d\.\d)\s*(?:L)?", title)
        if ml:
            specs["engine_size_cc"] = str(int(round(float(ml.group(1)) * 1000)))

    # Transmission
    if re.search(r"\bMT\b|\bManual\b", title, re.I) or "เกียร์ธรรมดา" in desc_plain:
        specs["transmission"] = "Manual"
    elif re.search(r"\bAT\b|\bAutomatic\b", title, re.I) or "เกียร์อัตโนมัติ" in desc_plain or "อัตโนมัติ" in desc_plain:
        specs["transmission"] = "Automatic"

    # Fuel
    if re.search(r"ดีเซล|diesel", desc_plain, re.I):
        specs["fuel"] = "Diesel"
    elif re.search(r"ไฮบริด|hybrid", desc_plain, re.I):
        specs["fuel"] = "Hybrid"
    elif re.search(r"เบนซิน|petrol|gasoline", desc_plain, re.I):
        specs["fuel"] = "Petrol"

    # Body type
    for bt in ["Pickup", "Truck", "Coupe", "Sedan", "Hatchback", "SUV", "Van", "Wagon"]:
        if re.search(r"\b" + bt + r"\b", title, re.I):
            specs["body_type"] = bt
            break
    if "กระบะ" in desc_plain or "กระบะ" in meta_desc:
        specs["body_type"] = "Pickup"

    # Mileage
    mm = re.search(r"เลขไมล์\s*:?\s*([\d,]+)", desc_plain + " " + text_all)
    if mm:
        specs["mileage_km"] = clean_number(mm.group(1))

    # Colour
    cm = re.search(r"สี\s*[:\-]?\s*([^\n]+)", desc_plain)
    color_text = cm.group(1) if cm else (desc_plain + " " + title)
    if re.search(r"ขาว|white", color_text, re.I):
        specs["colour"] = "White"
    elif re.search(r"ดำ|black", color_text, re.I):
        specs["colour"] = "Black"
    elif re.search(r"เทา|grey|gray", color_text, re.I):
        specs["colour"] = "Grey"
    elif re.search(r"เงิน|silver", color_text, re.I):
        specs["colour"] = "Silver"
    elif re.search(r"แดง|red", color_text, re.I):
        specs["colour"] = "Red"
    elif re.search(r"บรอนซ์|bronze", color_text, re.I):
        specs["colour"] = "Bronze"
    elif re.search(r"น้ำเงิน|blue", color_text, re.I):
        specs["colour"] = "Blue"

    # Generic table pairs fallback for specs
    tp = extract_table_pairs_from_soup(soup)
    for k, v in tp.items():
        if "mileage" in k and "mileage_km" not in specs:
            specs["mileage_km"] = normalize_mileage(v)
        elif "year" in k and "year" not in specs:
            yr2 = extract_year(v)
            if yr2:
                specs["year"] = yr2
        elif ("engine" in k and "size" in k) or k == "engine":
            if "engine_size_cc" not in specs:
                specs["engine_size_cc"] = normalize_cc(v)
        elif k in ("transmission", "gearbox") and "transmission" not in specs:
            specs["transmission"] = _map_trans(v)
        elif k in ("fuel", "fuel type") and "fuel" not in specs:
            specs["fuel"] = _map_fuel(v)
        elif k in ("color", "colour", "body color") and "colour" not in specs:
            specs["colour"] = _clean_colour(v)
        elif k in ("body type",) and "body_type" not in specs:
            specs["body_type"] = clean_text(v)
        elif k in ("seats",) and "seats" not in specs:
            specs["seats"] = clean_number(v)
        elif k in ("doors",) and "doors" not in specs:
            specs["doors"] = clean_number(v)
        elif k in ("drive", "drivetrain") and "drivetrain" not in specs:
            specs["drivetrain"] = _map_drive(v)
        elif k in ("steering",) and "steering" not in specs:
            specs["steering"] = _map_steering(v)

    row["country"] = "Thailand"

    # Images: collect all gallery_ from img/a/srcset
    raw_imgs = []
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        raw_imgs.append(og.get("content"))
    for img in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original", "data-lazy-src"):
            v = img.get(attr)
            if v and "icarcdn.com" in v:
                raw_imgs.append(v)
        srcset = img.get("srcset") or img.get("data-srcset")
        if srcset:
            for part in srcset.split(","):
                u = part.strip().split(" ")[0]
                if "icarcdn.com" in u:
                    raw_imgs.append(u)
    for a in soup.find_all("a", href=True):
        if "icarcdn.com" in a["href"]:
            raw_imgs.append(a["href"])

    folder = None
    for u in raw_imgs:
        mm = re.search(r"/(\d+)/gallery_", u)
        if mm:
            folder = mm.group(1)
            break

    image_urls = []
    seen_img = set()
    for u in raw_imgs:
        if "gallery_" not in u.lower():
            continue
        if folder and f"/{folder}/gallery_" not in u:
            continue
        if any(x in u.lower() for x in ("main-s_", "profile_pic", "qr-code", "icarcdn.com/images")):
            continue
        u2 = re.sub(r"\.webp$", "", u.split("?")[0], flags=re.I)
        if u2 not in seen_img:
            seen_img.add(u2)
            image_urls.append(u2)
    row["image_urls"] = image_urls[:30]
    row["specs"] = specs
    return row


# ============================================================
# GENERIC
# ============================================================
def parse_generic(soup, url):
    product = find_vehicle_jsonld(soup)
    jfields = jsonld_fields(product)
    text_all = visible_text(soup)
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

    for k in ("year", "mileage_km", "engine_size_cc", "transmission", "fuel", "drivetrain", "steering", "body_type", "colour"):
        if jfields.get(k):
            specs[k] = jfields[k]

    row["fob_price"] = jfields.get("fob_price", NOT_AVAILABLE)
    row["currency"] = jfields.get("currency", NOT_AVAILABLE)

    # Description
    desc = product.get("description")
    if desc:
        row["description"] = f"<p>{clean_text(desc)}</p>"
    elif meta_desc:
        row["description"] = f"<p>{meta_desc}</p>"
    else:
        row["description"] = NOT_AVAILABLE

    # Generic table pairs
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
        elif k in ("engine", "engine size", "displacement") and "engine_size_cc" not in specs:
            specs["engine_size_cc"] = normalize_cc(v)
        elif k == "transmission" and "transmission" not in specs:
            specs["transmission"] = _map_trans(v)
        elif k == "fuel" and "fuel" not in specs:
            specs["fuel"] = _map_fuel(v)
        elif k in ("drive", "drivetrain") and "drivetrain" not in specs:
            specs["drivetrain"] = _map_drive(v)
        elif k in ("steering", "steering type") and "steering" not in specs:
            specs["steering"] = _map_steering(v)
        elif k in ("body type", "body") and "body_type" not in specs:
            specs["body_type"] = clean_text(v)
        elif k in ("color", "colour") and "colour" not in specs:
            specs["colour"] = _clean_colour(v)
        elif k == "seats" and "seats" not in specs:
            specs["seats"] = clean_number(v)
        elif k == "doors" and "doors" not in specs:
            specs["doors"] = clean_number(v)
        elif k == "chassis" and "chassis_number" not in specs:
            ch = clean_text(v)
            if "*" not in ch and ch not in (":", "-", ""):
                specs["chassis_number"] = ch
        elif k in ("dimension", "dimensions") and "dimension" not in specs:
            specs["dimension"] = clean_text(v)
        elif k == "m3" and "dimension" not in specs:
            specs["dimension"] = clean_number(v)
        elif k == "body length" and "body_length" not in specs:
            specs["body_length"] = clean_number(v)
        elif k in ("price", "fob price") and row["fob_price"] == NOT_AVAILABLE:
            pr, cur = _extract_price_from_text(v, row["currency"])
            if pr != NOT_AVAILABLE:
                row["fob_price"] = pr
                row["currency"] = cur

    # Features from generic feature container (active only)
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

    # Images generic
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
    row["image_urls"] = image_urls[:30]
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
                make = seg.replace("used-", "")
                model = segments[i + 1].replace("-", " ")
                return _pretty_brand(make), _pretty_model(model)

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
    else:
        parsed = parse_generic(soup, url)

    specs = parsed.get("specs") or {}
    image_urls = parsed.get("image_urls") or []

    title = _na_if_empty(parsed.get("title"))
    make = _na_if_empty(parsed.get("make"))
    model = _na_if_empty(parsed.get("model"))

    if make == NOT_AVAILABLE or model == NOT_AVAILABLE:
        url_make, url_model = make_model_from_url(url)
        if make == NOT_AVAILABLE and url_make:
            make = url_make
        if model == NOT_AVAILABLE and url_model:
            model = url_model

    # Description plain for category/new_or_used
    desc_raw = parsed.get("description") or ""
    desc_plain = BeautifulSoup(str(desc_raw), "lxml").get_text(" ", strip=True) if desc_raw and desc_raw != NOT_AVAILABLE else ""

    # Category
    combined_for_cat = " ".join([
        title,
        desc_plain,
        str(specs.get("body_type", "")),
        " ".join(str(v) for v in specs.values() if v),
    ])
    if re.search(r"\bpickup\b|\bpick-up\b|กระบะ", combined_for_cat, re.I):
        category = "cars"
    else:
        category = classify_listing_category(combined_for_cat, specs.get("body_type"))
        if re.search(r"\bHours\b", desc_plain, re.I) and re.search(r"Weight|Loader|Excavator|Backhoe|Digger|Roller|Tractor", desc_plain + " " + title, re.I):
            category = "machinery"

    # new_or_used
    new_or_used = parsed.get("new_or_used")
    if not new_or_used or new_or_used == NOT_AVAILABLE:
        combined_nu = " ".join([
            title,
            parsed.get("meta_title") or "",
            parsed.get("meta_description") or "",
            desc_plain,
        ])
        new_or_used = explicit_new_used(combined_nu)

    # Ensure make/model pretty
    if make != NOT_AVAILABLE:
        make = _pretty_brand(make)
    if model != NOT_AVAILABLE:
        model = _pretty_model(model)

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

    row = apply_ai_if_enabled(row, config)
    return row, image_urls
