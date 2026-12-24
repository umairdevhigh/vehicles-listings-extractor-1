import base64
import json
import os
import uuid

import requests
import streamlit as st


def secret(name, default=""):
    try:
        return st.secrets[name]
    except Exception:
        return os.getenv(name, default)


GITHUB_TOKEN = secret("GITHUB_TOKEN", "")
GITHUB_REPO = secret("GITHUB_REPO", "")
GITHUB_BRANCH = secret("GITHUB_BRANCH", "main")
WORKFLOW_FILE = "scrape.yml"


def gh_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def gh_put_file(path, data, message):
    if isinstance(data, str):
        data = data.encode("utf-8")
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    payload = {
        "message": message,
        "content": base64.b64encode(data).decode("ascii"),
        "branch": GITHUB_BRANCH,
    }
    response = requests.put(url, headers=gh_headers(), json=payload, timeout=30)
    if response.status_code not in (200, 201):
        raise RuntimeError(response.text)
    return True


def trigger_workflow(job_file, batch_start, batch_size):
    url = (
        f"https://api.github.com/repos/{GITHUB_REPO}/actions/"
        f"workflows/{WORKFLOW_FILE}/dispatches"
    )
    payload = {
        "ref": GITHUB_BRANCH,
        "inputs": {
            "job_file": job_file,
            "batch_start": str(batch_start),
            "batch_size": str(batch_size),
        },
    }
    response = requests.post(url, headers=gh_headers(), json=payload, timeout=30)
    if response.status_code != 204:
        raise RuntimeError(response.text)


st.set_page_config(page_title="Vehicle Extractor", page_icon="🚗")
st.title("🚗 Vehicle Listing Extractor")
st.caption("CSV + image ZIP. Missing value = Not Available. No invented data.")

urls_text = st.text_area(
    "Vehicle / category URLs (one per line)",
    height=180,
    placeholder="https://www.jaftim.com/used-toyota/hilux/21700",
)

col1, col2 = st.columns(2)
with col1:
    batch_start = st.number_input("Batch start", min_value=0, value=0)
with col2:
    batch_size = st.number_input("Batch size", min_value=1, max_value=2000, value=500)

col3, col4 = st.columns(2)
with col3:
    delay_min = st.slider("Delay min (sec)", 1.0, 10.0, 1.5, 0.5)
with col4:
    delay_max = st.slider("Delay max (sec)", 2.0, 20.0, 4.0, 0.5)

content_mode = st.radio(
    "Description / Meta",
    ["Copy from site", "AI generate"],
    horizontal=True,
)

st.subheader("Image processing")
col5, col6, col7 = st.columns(3)
with col5:
    resize = st.checkbox("Resize", value=False)
with col6:
    use_logo = st.checkbox("Logo", value=False)
with col7:
    use_watermark = st.checkbox("Watermark", value=False)

logo_file = st.file_uploader("Logo", type=["png", "jpg", "jpeg"]) if use_logo else None
watermark_text = st.text_input("Watermark text") if use_watermark else ""
watermark_file = (
    st.file_uploader("Watermark image", type=["png", "jpg", "jpeg"])
    if use_watermark
    else None
)

st.caption("Mirror flip OFF. Image limit 30. ZIP aur CSV names same honge.")

if st.button("🚀 Submit Job", type="primary"):
    urls = [
        line.strip()
        for line in urls_text.splitlines()
        if line.strip().startswith("http")
    ]

    if not urls:
        st.error("Valid URL nahi mila.")
    elif not GITHUB_TOKEN or not GITHUB_REPO:
        st.error("GITHUB_TOKEN / GITHUB_REPO secrets missing.")
    else:
        try:
            settings = {
                "content_mode": "ai" if content_mode == "AI generate" else "copy",
                "use_playwright": True,
                "use_curl_cffi": True,
                "delay_min": float(delay_min),
                "delay_max": float(delay_max),
                "max_images": 30,
                "resize": resize,
                "logo_path": "",
                "watermark_text": watermark_text,
                "watermark_image_path": "",
                "max_links_per_category": 200,
                "gemini_model": "gemini-2.5-flash",
            }

            if logo_file:
                logo_path = f"assets/logo_{uuid.uuid4().hex}.png"
                gh_put_file(logo_path, logo_file.getvalue(), "Add logo")
                settings["logo_path"] = logo_path

            if watermark_file:
                wm_path = f"assets/watermark_{uuid.uuid4().hex}.png"
                gh_put_file(wm_path, watermark_file.getvalue(), "Add watermark")
                settings["watermark_image_path"] = wm_path

            job = {
                "urls": urls,
                "batch_start": int(batch_start),
                "batch_size": int(batch_size),
                "settings": settings,
            }

            job_file = f"jobs/job_{uuid.uuid4().hex}.json"
            gh_put_file(
                job_file,
                json.dumps(job, indent=2),
                "Create vehicle scrape job",
            )

            trigger_workflow(job_file, batch_start, batch_size)

            st.success("Job submitted.")
            st.markdown(
                f"[Open GitHub Actions](https://github.com/{GITHUB_REPO}/actions)"
            )
        except Exception as exc:
            st.error(f"Job submit failed: {exc}")