import os
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from .fetcher import fetch_bytes
from .utils import image_filename


def _open_rgb(raw):
    image = Image.open(BytesIO(raw))

    # Palette + transparency warning fix
    if image.mode == "P" and "transparency" in image.info:
        image = image.convert("RGBA")

    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGB")

    return image


def _paste_logo(image, logo_path):
    if not logo_path or not os.path.exists(logo_path):
        return image

    logo = Image.open(logo_path).convert("RGBA")
    max_w = int(image.width * 0.15)
    max_h = int(image.height * 0.15)
    logo.thumbnail((max_w, max_h), Image.LANCZOS)
    image.paste(logo, (12, 12), logo)
    return image


def _add_watermark_text(image, text):
    if not text:
        return image

    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None

    bbox = draw.textbbox((0, 0), text, font=font)
    x = (image.width - (bbox[2] - bbox[0])) // 2
    y = (image.height - (bbox[3] - bbox[1])) // 2
    draw.text((x, y), text, font=font, fill=(255, 255, 255))
    return image


def _add_watermark_image(image, watermark_path):
    if not watermark_path or not os.path.exists(watermark_path):
        return image

    mark = Image.open(watermark_path).convert("RGBA")
    max_w = int(image.width * 0.35)
    max_h = int(image.height * 0.35)
    mark.thumbnail((max_w, max_h), Image.LANCZOS)

    x = (image.width - mark.width) // 2
    y = (image.height - mark.height) // 2
    image.paste(mark, (x, y), mark)
    return image


def process_image(raw, config):
    image = _open_rgb(raw)

    # Junk / icon / tracking pixels reject
    if image.width < 120 or image.height < 90:
        raise ValueError("image too small")

    # Mirror flip intentionally OFF
    # (Right Hand steering photos sahi dikhein)

    if config.get("resize"):
        image.thumbnail((1600, 1600), Image.LANCZOS)

    if config.get("logo_path"):
        image = _paste_logo(image, config["logo_path"])

    if config.get("watermark_text"):
        image = _add_watermark_text(image, config["watermark_text"])

    if config.get("watermark_image_path"):
        image = _add_watermark_image(image, config["watermark_image_path"])

    output = BytesIO()
    image.save(output, format="JPEG", quality=85, optimize=True)
    return output.getvalue()


def process_vehicle_images(image_urls, code, config, output_dir):
    max_images = min(int(config.get("max_images", 30)), 30)

    image_dir = os.path.join(output_dir, "images")
    os.makedirs(image_dir, exist_ok=True)

    saved_urls = []
    saved_files = []

    for url in image_urls[:max_images]:
        try:
            raw = fetch_bytes(url, config)
            file_name = image_filename(code, len(saved_files) + 1)
            processed = process_image(raw, config)

            path = os.path.join(image_dir, file_name)
            with open(path, "wb") as file:
                file.write(processed)

            saved_urls.append(url)
            saved_files.append(file_name)
        except Exception:
            # Fail hui image dono columns se out + ZIP me bhi nahi
            continue

    return saved_urls, saved_files
