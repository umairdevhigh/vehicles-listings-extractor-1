NOT_AVAILABLE = "Not Available"

CSV_COLUMNS = [
    "uml_stock_id",
    "source_stock_id",
    "source_url",
    "new_or_used",
    "stock_owner",
    "listing_category",
    "title",
    "make",
    "model",
    "model_code",
    "year",
    "fob_price",
    "currency",
    "mileage_km",
    "engine_size_cc",
    "engine_number",
    "chassis_number",
    "transmission",
    "fuel",
    "drivetrain",
    "steering",
    "body_type",
    "body_length",
    "dimension",
    "doors",
    "seats",
    "colour",
    "country",
    "features",
    "description",
    "meta_title",
    "meta_description",
    "image_urls",
    "image_files",
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) "
    "Gecko/20100101 Firefox/126.0",
]

MACHINERY_KEYWORDS = [
    "excavator", "bulldozer", "grader", "tractor", "forklift", "crane",
    "loader", "backhoe", "harvester", "compressor", "generator",
    "jcb", "komatsu", "kubota", "iseki", "sakai", "bobcat",
]

BUS_KEYWORDS = [
    "bus", "coaster", "coach", "minibus", "microbus", "commuter",
]

PICKUP_KEYWORDS = [
    "pickup", "pick up", "hilux", "ranger", "d-max", "dmax",
    "navara", "triton", "d-max", "pickup truck",
]

HEAVY_TRUCK_KEYWORDS = [
    "truck", "lorry", "dump", "tipper", "tanker", "trailer",
    "prime mover", "cargo", "freight", "hino", "dyna",
    "man tgx", "scania", "fuso", "isuzu frr", "isuzu fnr",
]

BAD_IMAGE_WORDS = [
    "logo", "icon-", "sprite", "placeholder", "payment",
    "visa", "mastercard", "paypal", "spinner", "avatar",
    "flag", "banner", "slick-arrow", "owl-",
]

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "fbclid", "gclid", "yclid", "auc",
    "ref", "referrer", "source",
}