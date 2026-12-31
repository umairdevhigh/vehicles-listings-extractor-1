NOT_AVAILABLE = "Not Available"

CSV_COLUMNS = [
    "admin_stock_id",
    "stock_owner",
    "source_stock_id",
    "source_url",
    "category",
    "condition",
    "title",
    "make",
    "model",
    "model_code",
    "year",
    "fob_price",
    "currency",
    "mileage_km",
    "operating_hours",
    "engine_size_cc",
    "engine_code",
    "engine_number",
    "chassis_number",
    "transmission",
    "fuel",
    "drivetrain",
    "steering",
    "body_type",
    "body_length",
    "dimension",
    "width",
    "height",
    "volume_m3",
    "horsepower",
    "torque",
    "wheelbase",
    "curb_weight_kg",
    "fuel_tank_l",
    "gear_count",
    "gear_type",
    "manufacture_date",
    "first_registration_date",
    "grade",
    "location",
    "data_quality_notes",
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
    "roller", "compactor", "paver", "asphalt", "tandem roller", "bomag", "road roller",
]

BUS_KEYWORDS = [
    "bus", "coaster", "coach", "minibus", "microbus", "commuter",
]

PICKUP_KEYWORDS = [
    "pickup", "pick up", "pick-up", "hilux", "ranger", "d-max", "dmax",
    "navara", "triton", "pickup truck", "กระบะ",
]

HEAVY_TRUCK_KEYWORDS = [
    "truck", "lorry", "dump", "tipper", "tanker", "trailer",
    "prime mover", "cargo", "freight", "hino", "dyna",
    "man tgx", "scania", "fuso", "isuzu frr", "isuzu fnr",
]

BAD_IMAGE_WORDS = [
    "logo", "icon-", "icon_", "sprite", "placeholder", "payment",
    "visa", "mastercard", "paypal", "spinner", "avatar",
    "flag", "banner", "slick-arrow", "owl-", "swiper",
    "carousel-control", "thumb-arrow", "no-image", "noimage",
    "default", "yandex", "google-analytics", "doubleclick",
    "transparent", "1x1", "loading", "share", "button", "btn.",
    "btn_", "promo", "coupon", "signup", "sign-up", "header",
    "footer", "arrow-prev", "arrow-next", "prev.png", "next.png",
    "purchase_flow", "earn-10points", "stocklist/new-download",
    "share_button", "class-not-opera", "icon_promotion",
    "main-s_", "profile_pic", "qr-code", "icarcdn.com/images",
]

UI_FEATURE_WORDS = {
    "FAVORITES", "NOTIFY ME", "SAVE SEARCH", "EASY INQUIRY", "MARINE INSURANCE",
    "BUY NOW", "PRICE QUOTE", "LOGIN", "REGISTER", "COMPARE", "SHARE", "PRINT",
    "CONTACT", "INQUIRY", "VIEW MORE", "READ MORE", "SHOW MORE", "LESS",
    "ADD TO FAVORITES", "ADD TO COMPARE", "SEND INQUIRY", "REQUEST PRICE",
    "CALCULATE SHIPPING", "ESTIMATE SHIPPING", "INSURANCE", "WARRANTY",
    "HOME", "ABOUT", "FAQ", "PRIVACY", "TERMS",
}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "fbclid", "gclid", "yclid", "auc",
    "ref", "referrer", "source", "business",
}
