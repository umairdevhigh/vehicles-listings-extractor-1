import base64
import io
import json
import os
import time
import uuid
import zipfile
from datetime import datetime

import pandas as pd
import requests
import streamlit as st


# ============================================================
# SECRETS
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

LOGO_URL = "https://www.universalmotorsltd.com/assets/images/logo-official.png"

# Seasonal palette updates automatically from the calendar month (Northern Hemisphere).
def get_seasonal_theme(month=None):
    month = month or datetime.now().month
    if month in (12, 1, 2):
        return {"name": "Winter", "accent": "#83D8F2", "glow": "rgba(91, 190, 235, 0.20)", "glow2": "rgba(164, 190, 255, 0.15)", "base": "#F3FAFF"}
    if month in (3, 4, 5):
        return {"name": "Spring", "accent": "#8ADFC1", "glow": "rgba(116, 220, 183, 0.19)", "glow2": "rgba(190, 164, 255, 0.15)", "base": "#F5FCFA"}
    if month in (6, 7, 8):
        return {"name": "Summer", "accent": "#F7C66A", "glow": "rgba(255, 190, 92, 0.19)", "glow2": "rgba(90, 205, 224, 0.15)", "base": "#FFFBF4"}
    return {"name": "Autumn", "accent": "#E9A16F", "glow": "rgba(229, 139, 83, 0.18)", "glow2": "rgba(176, 130, 190, 0.15)", "base": "#FCF8F5"}

SEASON = get_seasonal_theme()

st.set_page_config(
    page_title="Universal Motors · Vehicle Listing Extractor",
    page_icon="🚗",
    layout="wide",
)

for k, v in {
    "job_submitted": False,
    "submit_time": 0.0,
    "run_id": None,
    "job_file": "",
    "job_id": "",
    "artifact_cache": {},
    "total_input_urls": 0,
}.items():
    if k not in st.session_state:
        st.session_state[k] = v


# ============================================================
# CSS — Universal Motors branding
# ============================================================
seasonal_css = (
    """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

:root {
  --um-primary: #25254E;
  --um-gold: #FAB619;
  --um-red: #CB2127;
  --um-green: #26D467;
  --um-bg: #F5FCFF;
}

:root {
  --season-accent: ${SEASON["accent"]};
  --season-glow: ${SEASON["glow"]};
  --season-glow-2: ${SEASON["glow2"]};
  --season-base: ${SEASON["base"]};
}

.stApp {
  background: var(--season-base);
  position: relative;
  isolation: isolate;
}
.stApp::before, .stApp::after {
  content: ""; position: fixed; inset: -18%;
  z-index: -1; pointer-events: none;
  background:
    radial-gradient(ellipse at 12% 18%, var(--season-glow), transparent 38%),
    radial-gradient(ellipse at 84% 28%, var(--season-glow-2), transparent 36%),
    radial-gradient(ellipse at 54% 88%, var(--season-glow), transparent 40%);
  animation: seasonal-drift 26s ease-in-out infinite alternate;
  will-change: transform;
}
.stApp::after {
  opacity: .55; filter: blur(26px);
  animation-duration: 36s; animation-direction: alternate-reverse;
}
@keyframes seasonal-drift {
  0% { transform: translate3d(-2%, -1%, 0) scale(1); }
  50% { transform: translate3d(2%, 1.5%, 0) scale(1.05); }
  100% { transform: translate3d(-1%, 2%, 0) scale(1.02); }
}
header[data-testid="stHeader"] { display: none; }
.block-container { padding-top: 1.6rem; max-width: 1240px; position: relative; z-index: 1; }

.um-header {
  display: flex; align-items: center; gap: 18px;
  padding: 18px 24px; margin-bottom: 1.4rem;
  background: linear-gradient(115deg, rgba(37,37,78,.97), rgba(48,58,103,.94));
  border-radius: 16px;
  border-left: 6px solid var(--season-accent);
  box-shadow: 0 8px 28px rgba(37,37,78,0.19), 0 0 26px var(--season-glow);
  color: #ffffff;
  position: relative; overflow: hidden;
}
.um-header::after {
  content: ""; position: absolute; width: 260px; height: 260px;
  right: -90px; top: -150px; border-radius: 50%;
  border: 1px solid rgba(255,255,255,.10);
  box-shadow: 0 0 0 22px rgba(255,255,255,.025), 0 0 0 46px rgba(255,255,255,.02);
  pointer-events: none;
}
.um-logo { height: 68px; width: auto; max-width: 220px; object-fit: contain; position: relative; z-index: 1; }
.um-title { position: relative; z-index: 1; }
.um-title h1 {
  color: #ffffff; font-size: 1.75rem;
  font-weight: 800; margin: 0; letter-spacing: -0.02em;
}
.um-title p { color: rgba(255,255,255,0.78); margin: 4px 0 0; font-size: 0.9rem; }
.um-season { display: inline-flex; align-items: center; gap: 7px; margin-top: 9px; padding: 4px 10px; border: 1px solid rgba(255,255,255,.18); border-radius: 99px; color: var(--season-accent); background: rgba(255,255,255,.07); font-size: .68rem; font-weight: 700; letter-spacing: .11em; text-transform: uppercase; }

div.stButton > button {
  border-radius: 10px; font-weight: 600;
  border: 1px solid #e6edf2;
}
div.stButton > button[kind="primary"] {
  background: var(--um-primary); color: #fff; border: none;
}
div.stButton > button[kind="primary"]:hover {
  background: var(--um-gold); color: var(--um-primary);
}

.um-stats {
  display: grid; grid-template-columns: repeat(5, 1fr);
  gap: 12px; margin: 1rem 0 0.8rem;
}
.um-stat {
  background: #fff; border-radius: 14px; padding: 14px 16px;
  border: 1px solid #e6edf2;
  box-shadow: 0 2px 6px rgba(37,37,78,0.05);
}
.um-stat .label {
  font-size: 0.7rem; text-transform: uppercase;
  letter-spacing: 0.06em; color: #7a7a94; font-weight: 600;
}
.um-stat .value {
  font-size: 1.65rem; font-weight: 800;
  color: var(--um-primary); margin-top: 4px; line-height: 1.1;
}
.um-stat.done .value { color: var(--um-green); }
.um-stat.pending .value { color: var(--um-gold); }
.um-stat.sold .value { color: var(--um-red); }
.um-stat.failed .value { color: #8a8aa0; }

.um-progress-wrap {
  background: #fff; border-radius: 14px; padding: 16px 18px;
  border: 1px solid #e6edf2; margin-bottom: 1rem;
}
.um-progress-label {
  display: flex; justify-content: space-between;
  font-size: 0.8rem; color: #5a5a7a; margin-bottom: 8px; font-weight: 600;
}
.um-progress-track {
  height: 10px; background: #eef4f8; border-radius: 99px; overflow: hidden;
}
.um-progress-fill {
  height: 100%;
  background: linear-gradient(90deg, var(--um-primary), var(--um-green));
  border-radius: 99px;
  transition: width 0.4s ease;
}

.um-footer {
  position: fixed; bottom: 14px; left: 22px; z-index: 999;
  font-size: 0.72rem; color: #6a6a85;
  background: rgba(255,255,255,0.92);
  padding: 6px 12px; border-radius: 10px;
  border: 1px solid #e6edf2;
  backdrop-filter: blur(6px);
}
.um-footer b { color: var(--um-primary); }
.um-footer a { color: var(--um-gold); text-decoration: none; font-weight: 600; }

.stExpander { border: 1px solid #e6edf2 !important; border-radius: 12px !important; }
div[data-testid="stTextArea"] textarea { border-radius: 10px !important; }

@media (prefers-reduced-motion: reduce) {
  .stApp::before, .stApp::after { animation: none !important; }
  .um-progress-fill { transition: none !important; }
}
</style>
    """
).replace('${SEASON["accent"]}', SEASON["accent"]).replace('${SEASON["glow"]}', SEASON["glow"]).replace('${SEASON["glow2"]}', SEASON["glow2"]).replace('${SEASON["base"]}', SEASON["base"])
st.markdown(seasonal_css, unsafe_allow_html=True)


# ============================================================
# HEADER
# ============================================================
st.markdown(
    f"""
<div class="um-header">
  <img class="um-logo" src="{LOGO_URL}" onerror="this.style.display='none'" />
  <div class="um-title">
    <h1>Vehicle Listing Extractor</h1>
    <p>Universal Motors Ltd · Bulk vehicle data &amp; image export</p>
    <span class="um-season">✦ {SEASON["name"]} ambience</span>
  </div>
</div>
""",
    unsafe_allow_html=True,
)


# ============================================================
# GITHUB API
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
    return None, "Run is still queued. Please wait a moment and refresh."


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
    result = {
        "csv_bytes": None, "csv_name": None,
        "images_zip_bytes": None, "images_zip_name": None,
        "log_text": None, "sold_text": None, "failed_text": None, "done_text": None,
    }
    try:
        with zipfile.ZipFile(io.BytesIO(artifact_zip_bytes)) as zf:
            for name in zf.namelist():
                low = name.lower()
                base = os.path.basename(name)
                if low.endswith("vehicles.csv"):
                    result["csv_bytes"] = zf.read(name)
                    result["csv_name"] = base
                elif low.endswith("vehicle_images.zip"):
                    result["images_zip_bytes"] = zf.read(name)
                    result["images_zip_name"] = base
                elif low.endswith("run.log"):
                    try:
                        result["log_text"] = zf.read(name).decode("utf-8", errors="replace")
                    except Exception:
                        pass
                elif low.endswith("sold_urls.txt"):
                    result["sold_text"] = zf.read(name).decode("utf-8", errors="replace")
                elif low.endswith("failed_urls.txt"):
                    result["failed_text"] = zf.read(name).decode("utf-8", errors="replace")
                elif low.endswith("done_urls.txt"):
                    result["done_text"] = zf.read(name).decode("utf-8", errors="replace")
    except Exception as exc:
        result["log_text"] = f"Artifact unzip error: {exc}"
    return result


def count_lines(text):
    if not text:
        return 0
    return len([ln for ln in text.splitlines() if ln.strip()])


def get_progress(job_id):
    """Read progress via GitHub API (bypasses raw CDN cache)."""
    if not job_id or not GITHUB_REPO:
        return None
    try:
        url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/jobs/progress_{job_id}.json"
        r = requests.get(
            url,
            params={"ref": GITHUB_BRANCH, "t": int(time.time())},
            headers=gh_headers(),
            timeout=15,
        )
        if r.status_code == 200:
            data = r.json()
            content = base64.b64decode(data["content"]).decode("utf-8")
            return json.loads(content)
    except Exception:
        pass
    # Fallback to raw
    try:
        raw_url = (
            f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/"
            f"jobs/progress_{job_id}.json?t={int(time.time())}"
        )
        r = requests.get(raw_url, timeout=15)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def render_stats(total, done, pending, sold, failed, pct):
    st.markdown(
        f"""
<div class="um-progress-wrap">
  <div class="um-progress-label"><span>Extraction progress</span><span>{pct}%</span></div>
  <div class="um-progress-track"><div class="um-progress-fill" style="width:{pct}%"></div></div>
</div>
<div class="um-stats">
  <div class="um-stat"><div class="label">Total URLs</div><div class="value">{total}</div></div>
  <div class="um-stat done"><div class="label">Done</div><div class="value">{done}</div></div>
  <div class="um-stat pending"><div class="label">Pending</div><div class="value">{pending}</div></div>
  <div class="um-stat sold"><div class="label">Sold</div><div class="value">{sold}</div></div>
  <div class="um-stat failed"><div class="label">Failed / Blocked</div><div class="value">{failed}</div></div>
</div>
""",
        unsafe_allow_html=True,
    )


# ============================================================
# INPUT FORM
# ============================================================
st.markdown("#### 📥 Input URLs")
urls_text = st.text_area(
    "URLs",
    height=160,
    placeholder="Paste URLs here — one URL per line",
    label_visibility="collapsed",
)
st.caption("One URL per line. Category pages are expanded automatically.")

c1, c2, c3, c4 = st.columns([1, 1, 1, 1])
with c1:
    batch_start = st.number_input("Batch start", min_value=0, value=0)
with c2:
    batch_size = st.number_input("Batch size", min_value=1, max_value=2000, value=500)
with c3:
    delay_min = st.slider("Delay min (s)", 1.0, 10.0, 1.5, 0.5)
with c4:
    delay_max = st.slider("Delay max (s)", 2.0, 20.0, 4.0, 0.5)

with st.expander("⚙️ Advanced — AI & Image Options"):
    content_mode = st.radio(
        "Description / Meta",
        ["Copy from site", "AI generate"],
        horizontal=True,
    )
    st.markdown("**Image processing**")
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

submit = st.button("🚀 Start Extraction", type="primary", use_container_width=True)


# ============================================================
# SUBMIT JOB
# ============================================================
if submit:
    urls = [ln.strip() for ln in urls_text.splitlines() if ln.strip().startswith("http")]
    if not urls:
        st.error("No valid URLs found.")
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
            job_id = uuid.uuid4().hex
            job_file = f"jobs/job_{job_id}.json"
            gh_put_file(job_file, json.dumps(job, indent=2), "Create vehicle scrape job")

            st.session_state["submit_time"] = time.time()
            st.session_state["job_submitted"] = True
            st.session_state["run_id"] = None
            st.session_state["job_file"] = job_file
            st.session_state["job_id"] = job_id
            st.session_state["artifact_cache"] = {}
            st.session_state["total_input_urls"] = len(urls)

            trigger_workflow(job_file, batch_start, batch_size)
            st.success("Job submitted successfully!")
            time.sleep(1)
            st.rerun()
        except Exception as exc:
            st.error(f"Job submit failed: {exc}")


# ============================================================
# STATUS
# ============================================================
if st.session_state.get("job_submitted"):
    st.markdown("### 📊 Run Status")

    top_a, top_b, top_c = st.columns([1, 1, 1])
    with top_a:
        refresh_now = st.button("🔄 Refresh", use_container_width=True)
    with top_b:
        auto_refresh = st.checkbox("Auto-refresh (3s)", value=False)
    with top_c:
        if st.button("🧹 Clear", use_container_width=True):
            st.session_state["job_submitted"] = False
            st.session_state["run_id"] = None
            st.session_state["job_id"] = ""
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

    total = st.session_state.get("total_input_urls", 0)
    job_id = st.session_state.get("job_id", "")

    if err and not run:
        st.info(err)
        render_stats(total, 0, total, 0, 0, 0)
        if auto_refresh:
            time.sleep(3)
            st.rerun()
    elif run:
        run_id = run.get("id")
        status = run.get("status")
        conclusion = run.get("conclusion")
        html_url = run.get("html_url", "")
        created_at = run.get("created_at", "")

        st.caption(
            f"Run `{run_id}` · Status: **{status}** · Conclusion: **{conclusion}** · Started: `{created_at}`"
        )
        if html_url:
            st.markdown(f"[🔗 Open Full GitHub Actions Logs]({html_url})")

        if status != "completed":
            progress = get_progress(job_id)
            if progress:
                p_total = int(progress.get("total", total))
                p_done = int(progress.get("done", 0))
                p_sold = int(progress.get("sold", 0))
                p_failed = int(progress.get("failed", 0))
                p_pending = int(progress.get("pending", max(0, p_total - p_done - p_sold - p_failed)))
                p_processed = p_done + p_sold + p_failed
                pct = 0 if p_total == 0 else min(100, int(round(p_processed * 100.0 / p_total)))
                render_stats(p_total, p_done, p_pending, p_sold, p_failed, pct)
                updated = progress.get("updated_at", "")
                if updated:
                    st.caption(f"Last update: {updated}")
            else:
                render_stats(total, 0, total, 0, 0, 0)
                st.caption("Waiting for progress data...")

            if auto_refresh:
                time.sleep(3)
                st.rerun()

        else:
            artifacts, art_err = get_run_artifacts(run_id)
            done_n = sold_n = failed_n = 0
            cached = None
            extracted = None

            if art_err:
                st.error(art_err)
            elif not artifacts:
                st.info("No artifact found.")
            else:
                for art in artifacts:
                    art_id = art["id"]
                    art_name = art["name"]
                    cache_key = f"artifact_{art_id}"
                    if cache_key not in st.session_state["artifact_cache"]:
                        if refresh_now or conclusion == "success":
                            with st.spinner("Downloading artifact..."):
                                try:
                                    raw_zip = download_artifact_zip(art_id)
                                    extracted = extract_artifact_outputs(raw_zip)
                                    st.session_state["artifact_cache"][cache_key] = {
                                        "raw_zip": raw_zip,
                                        "extracted": extracted,
                                        "name": art_name,
                                        "size": art.get("size_in_bytes", 0),
                                    }
                                except Exception as exc:
                                    st.error(f"Artifact download error: {exc}")
                    cached = st.session_state["artifact_cache"].get(cache_key)
                    if cached:
                        extracted = cached["extracted"]
                        break

            # Fallback to progress file if no artifact
            if extracted:
                done_n = count_lines(extracted.get("done_text"))
                sold_n = count_lines(extracted.get("sold_text"))
                failed_n = count_lines(extracted.get("failed_text"))
                pending_n = 0
                pct = 100
            else:
                progress = get_progress(job_id)
                if progress:
                    done_n = int(progress.get("done", 0))
                    sold_n = int(progress.get("sold", 0))
                    failed_n = int(progress.get("failed", 0))
                    pending_n = int(progress.get("pending", max(0, total - done_n - sold_n - failed_n)))
                    processed = done_n + sold_n + failed_n
                    pct = 0 if total == 0 else min(100, int(round(processed * 100.0 / total)))
                else:
                    pending_n = total
                    pct = 0

            render_stats(total, done_n, pending_n, sold_n, failed_n, pct)

            if conclusion == "success":
                st.success("Job completed successfully!")
            elif conclusion:
                st.error(f"Job failed: {conclusion}")

            if cached and extracted:
                art_name = cached["name"]
                raw_zip = cached["raw_zip"]

                st.markdown("#### 📦 Downloads")
                d1, d2, d3, d4, d5 = st.columns(5)

                with d1:
                    st.download_button(
                        label="Full Artifact (.zip)",
                        data=raw_zip,
                        file_name=f"{art_name}.zip",
                        mime="application/zip",
                        use_container_width=True,
                    )
                with d2:
                    if extracted.get("csv_bytes"):
                        csv_name = extracted.get("csv_name") or "vehicles.csv"
                        st.download_button(
                            label=f"⬇️ {csv_name}",
                            data=extracted["csv_bytes"],
                            file_name=csv_name,
                            mime="text/csv",
                            use_container_width=True,
                        )
                with d3:
                    if extracted.get("images_zip_bytes"):
                        img_name = extracted.get("images_zip_name") or "vehicle_images.zip"
                        mb = len(extracted["images_zip_bytes"]) / (1024 * 1024)
                        st.download_button(
                            label=f"⬇️ {img_name} ({mb:.1f} MB)",
                            data=extracted["images_zip_bytes"],
                            file_name=img_name,
                            mime="application/zip",
                            use_container_width=True,
                        )
                with d4:
                    if extracted.get("sold_text") is not None:
                        st.download_button(
                            label=f"⬇️ sold_urls.txt ({sold_n})",
                            data=extracted["sold_text"] or "",
                            file_name="sold_urls.txt",
                            mime="text/plain",
                            use_container_width=True,
                        )
                with d5:
                    if extracted.get("failed_text") is not None:
                        st.download_button(
                            label=f"⬇️ failed_urls.txt ({failed_n})",
                            data=extracted["failed_text"] or "",
                            file_name="failed_urls.txt",
                            mime="text/plain",
                            use_container_width=True,
                        )

                if extracted.get("csv_bytes"):
                    try:
                        df = pd.read_csv(
                            io.BytesIO(extracted["csv_bytes"]),
                            dtype=str,
                            keep_default_na=False,
                        )
                        st.markdown(f"#### 📋 CSV Preview — {len(df)} rows")
                        st.dataframe(df.head(20), use_container_width=True, height=380)
                    except Exception as exc:
                        st.warning(f"CSV preview error: {exc}")

                if extracted.get("log_text"):
                    with st.expander("📜 run.log"):
                        st.code(extracted["log_text"][-8000:])


# ============================================================
# FOOTER
# ============================================================
st.markdown(
    """
<div class="um-footer">
  Designed and Developed by: <b>Muhammad Umair SEO</b> ·
  <a href="mailto:umair@universalmotorsltd.com">umair@universalmotorsltd.com</a>
</div>
""",
    unsafe_allow_html=True,
)
