import re
import requests


def clean_ai_text(text):
    if not text:
        return ""
    text = str(text)
    text = text.replace("—", ", ").replace("–", ", ")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = text.replace("**", "")
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_sections(text):
    markers = {
        "===META_TITLE===": "meta_title",
        "===META_DESCRIPTION===": "meta_description",
        "===DESCRIPTION===": "description",
    }
    result = {}
    current = None
    lines = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped in markers:
            if current and lines:
                result[current] = "\n".join(lines).strip()
            current = markers[stripped]
            lines = []
        elif current:
            lines.append(line)

    if current and lines:
        result[current] = "\n".join(lines).strip()

    for key in list(result.keys()):
        result[key] = clean_ai_text(result[key])

    return result


def generate_ai_content(title, description, api_key, model="gemini-2.5-flash"):
    if not api_key or not title:
        return None

    prompt = f"""You are writing vehicle listing SEO content.

Vehicle title: {title}
Current description: {str(description)[:3000]}

Return exactly in this format, no extra text:

===META_TITLE===
[60 chars max, plain text]

===META_DESCRIPTION===
[155 chars max, plain text]

===DESCRIPTION===
[HTML paragraph, 2-4 paragraphs. Simple tags only: p, ul, li, strong, br]

Rules:
- Do not invent specs.
- Do not use em dash or markdown bold.
- Keep it factual and concise.
"""

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 1200,
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=90)
        if response.status_code != 200:
            return None
        text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        return parse_sections(text)
    except Exception:
        return None