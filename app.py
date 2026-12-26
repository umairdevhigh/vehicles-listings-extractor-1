import base64
import io
import json
import os
import time
import uuid
import zipfile
from datetime import datetime, timezone

import pandas as pd
import requests
import streamlit as st


# ============================================================
# CONFIG / SECRETS
# ============================================================
def secret(name, default=""):
    try:
        return st.secrets[name]
    except Exception:
        return os.getenv(name, default)


GITHUB_TOKEN = str(secret("GITHUB_TOKEN", "")).strip()
GITHUB_REPO = str(secret("GITHUB_REPO", "")).strip()
GITHUB_BRANCH = str(secret("GITHUB_BRANCH", "main")).strip()
WORKFLOW_FILE = "scrape.yml"

st.set_page_config(page_title="Vehicle Listing Extractor", page_icon="🚗", layout="wide")

for key, value in {
    "job_submitted": False,
    "submit_time": 0.0,
    "run_id": None,
    "job_file": "",
    "artifact_cache": {},
}.items():
    if key not in st.session_state:
        st.session_state[key] = value


# ============================================================
# GITHUB API HELPERS
# ============================================================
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
    r = requests.put(url, headers=gh_headers(), json=payload, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"GitHub file upload failed ({r.status_code}): {r.text}")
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
    r = requests.post(url, headers=gh_headers(), json=payload, timeout=30)
    if r.status_code != 204:
        raise RuntimeError(f"Workflow trigger failed ({r.status_code}): {r.text}")


def parse_github_time(ts):
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def find_run_for_submission():
    url = (
        f"https://api.github.com/repos/{GITHUB_REPO}/actions/"
        f"workflows/{WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=10"
    )
    r = requests.get(url, headers=gh_headers(), timeout=30)
    if r.status_code != 200:
        return None, f"Runs fetch failed ({r.status_code}): {r.text}"

    runs = r.json().get("workflow_runs", [])
    since = float(st.session_state.get("submit_time", 0)) - 10

    for run in runs:
        created = parse_github_time(run.get("created_at"))
        if created >= since:
            return run, None

    return None, "Run abhi queue mein hai, thoda wait karke Refresh dabao."


def get_run_by_id(run_id):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{run_id}"
    r = requests.get(url, headers=gh_headers(), timeout=30)
    if r.status_code != 200:
        return None, f"Run fetch failed ({r.status_code}): {r.text}"
    return r.json(), None


def get_run_artifacts(run_id):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs/{run_id}/artifacts"
    r = requests.get(url, headers=gh_headers(), timeout=30)
    if r.status_code != 200:
        return [], f"Artifact list failed ({r.status_code}): {r.text}"
    return r.json().get("artifacts", []), None


def download_artifact_zip(artifact_id):
    """
    GitHub artifact API 302 redirect karta hai signed URL par.
    Isliye pehle redirect manually follow karte hain bina Authorization header ke.
    """
    api_url = (
        f"https://api.github.com/repos/{GITHUB_REPO}/actions/"
        f"artifacts/{artifact_id}/zip"
    )
    r = requests.get(api_url, headers=gh_headers(), allow_redirects=False, timeout=60)

    if r.status_code in (301, 302, 303, 307, 308):
        location = r.headers.get("Location")
        if not location:
            raise RuntimeError("Artifact redirect Location missing")
        r2 = requests.get(location, timeout=180)
        if r2.status_code != 200:
            raise RuntimeError(f"Artifact download failed ({r2.status_code})")
        return r2.content

    if r.status_code == 200:
        return r.content

    raise RuntimeError(f"Artifact download failed ({r.status_code}): {r.text[:300]}")


def extract_artifact_outputs(artifact_zip_bytes):
    """
    Artifact zip ke andar se vehicles.csv aur vehicle_images.zip nikalta hai.
    """
    result = {
        "csv_bytes": None,
        "csv_name": None,
        "images_zip_bytes": None,
        "images_zip_name": None,
        "log_text": None,
    }
    try:
        with zipfile.ZipFile(io.BytesIO(artifact_zip_bytes)) as zf:
            for name in zf.namelist():
                low = name.lower()
                if low.endswith("vehicles.csv"):
                    result["csv_bytes"] = zf.read(name)
                    result["csv_name"] = os.path.basename(name)
                elif low.endswith("vehicle_images.zip"):
                    result["images_zip_bytes"] = zf.read(name)
                    result["images_zip_name"] = os.path.basename(name)
                elif low.endswith("run.log"):
                    try:
                        result["log_text"] = zf.read(name).decode("utf-8", errors="replace")
                    except Exception:
                        pass
    except Exception as exc:
        result["log_text"] = f"Artifact unzip error: {exc}"
    return result


# ============================================================
# UI HEADER
# ============================================================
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


# ============================================================
# SUBMIT JOB
# ============================================================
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

            st.session_state["submit_time"] = time.time()
            st.session_state["job_submitted"] = True
            st.session_state["run_id"] = None
            st.session_state["job_file"] = job_file
            st.session_state["artifact_cache"] = {}

            trigger_workflow(job_file, batch_start, batch_size)
            st.success("Job submitted successfully!")
            time.sleep(1)
            st.rerun()

        except Exception as exc:
            st.error(f"Job submit failed: {exc}")


# ============================================================
# STATUS + ARTIFACT DOWNLOADS
# ============================================================
if st.session_state.get("job_submitted"):
    st.divider()
    st.subheader("📊 Job Status")

    top_a, top_b, top_c = st.columns([1, 1, 1])
    with top_a:
        refresh_now = st.button("🔄 Refresh Status", use_container_width=True)
    with top_b:
        auto_refresh = st.checkbox("Auto-refresh every 5s", value=False)
    with top_c:
        if st.button("🧹 Clear Status", use_container_width=True):
            st.session_state["job_submitted"] = False
            st.session_state["run_id"] = None
            st.session_state["artifact_cache"] = {}
            st.rerun()

    run = None
    err = None

    if st.session_state.get("run_id"):
        run, err = get_run_by_id(st.session_state["run_id"])
    else:
        run, err = find_run_for_submission()
        if run:
            st.session_state["run_id"] = run["id"]

    if err and not run:
        st.info(err)
    elif run:
        run_id = run.get("id")
        status = run.get("status")          # queued, in_progress, completed
        conclusion = run.get("conclusion")  # success, failure, cancelled, None
        html_url = run.get("html_url", "")
        created_at = run.get("created_at", "")

        st.write(f"**Run ID:** `{run_id}`")
        st.write(f"**Status:** `{status}`")
        st.write(f"**Conclusion:** `{conclusion}`")
        if created_at:
            st.write(f"**Started:** `{created_at}`")

        if html_url:
            st.markdown(f"[🔗 Open Full GitHub Actions Logs]({html_url})")

        if status != "completed":
            st.warning("⏳ Job abhi chal raha hai...")
            if auto_refresh:
                time.sleep(5)
                st.rerun()

        else:
            if conclusion == "success":
                st.success("✅ Job mukammal ho gaya!")
            else:
                st.error(f"❌ Job fail hua: {conclusion}")

            artifacts, art_err = get_run_artifacts(run_id)
            if art_err:
                st.error(art_err)
            elif not artifacts:
                st.info("Koi artifact nahi mila.")
            else:
                for art in artifacts:
                    art_id = art["id"]
                    art_name = art["name"]
                    size_kb = art.get("size_in_bytes", 0) / 1024

                    st.markdown(f"### 📦 Artifact: `{art_name}` ({size_kb:.1f} KB)")

                    cache_key = f"artifact_{art_id}"
                    if cache_key not in st.session_state["artifact_cache"]:
                        if refresh_now or st.button(
                            f"⬇️ Load & Download {art_name}",
                            key=f"load_{art_id}",
                        ):
                            with st.spinner("Artifact download ho raha hai..."):
                                try:
                                    raw_zip = download_artifact_zip(art_id)
                                    extracted = extract_artifact_outputs(raw_zip)
                                    st.session_state["artifact_cache"][cache_key] = {
                                        "raw_zip": raw_zip,
                                        "extracted": extracted,
                                    }
                                except Exception as exc:
                                    st.error(f"Artifact download error: {exc}")

                    cached = st.session_state["artifact_cache"].get(cache_key)
                    if cached:
                        raw_zip = cached["raw_zip"]
                        extracted = cached["extracted"]

                        # Full artifact zip
                        st.download_button(
                            label=f"⬇️ Download Full Artifact ({art_name}.zip)",
                            data=raw_zip,
                            file_name=f"{art_name}.zip",
                            mime="application/zip",
                            key=f"dl_full_{art_id}",
                        )

                        # vehicles.csv direct
                        if extracted.get("csv_bytes"):
                            csv_name = extracted.get("csv_name") or "vehicles.csv"
                            st.download_button(
                                label=f"⬇️ Download {csv_name}",
                                data=extracted["csv_bytes"],
                                file_name=csv_name,
                                mime="text/csv",
                                key=f"dl_csv_{art_id}",
                            )

                            # CSV Preview
                            try:
                                df = pd.read_csv(io.BytesIO(extracted["csv_bytes"]))
                                st.write(f"**CSV Rows:** {len(df)} | **Columns:** {len(df.columns)}")
                                st.dataframe(df.head(10), use_container_width=True)
                            except Exception as exc:
                                st.warning(f"CSV preview error: {exc}")

                        # vehicle_images.zip direct
                        if extracted.get("images_zip_bytes"):
                            img_name = extracted.get("images_zip_name") or "vehicle_images.zip"
                            img_size_mb = len(extracted["images_zip_bytes"]) / (1024 * 1024)
                            st.download_button(
                                label=f"⬇️ Download {img_name} ({img_size_mb:.2f} MB)",
                                data=extracted["images_zip_bytes"],
                                file_name=img_name,
                                mime="application/zip",
                                key=f"dl_imgs_{art_id}",
                            )
                        else:
                            st.info("Is artifact mein vehicle_images.zip nahi mila.")

                        # run.log preview
                        if extracted.get("log_text") and conclusion != "success":
                            with st.expander("📜 run.log"):
                                st.code(extracted["log_text"][-5000:])
