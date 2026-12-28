import csv
import io
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, request, session, send_file, render_template

BASE_URL = "https://support.charusat.edu.in/FeesPaymentApp/"
FIELD_STUDENT = "ctl00$ContentPlaceHolder1$txtStudentID"
FIELD_SEARCH = "ctl00$ContentPlaceHolder1$btnSearch"
NAME_ID = "ContentPlaceHolder1_txtStudentName"

# Eight workers is a bounded, configurable ceiling. Do not remove the
# request pacing without permission from the portal administrator.
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "8"))
REQUEST_INTERVAL = float(os.environ.get("REQUEST_INTERVAL", "0.35"))
MAX_RANGE = 1001
TIMEOUT = (15, 45)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-deploying")
APP_PASSWORD = os.environ.get("APP_PASSWORD")
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)
jobs = {}
jobs_lock = threading.Lock()
rate_lock = threading.Lock()
next_request_at = 0.0
thread_local = threading.local()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CHARUSATLookup/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Connection": "keep-alive",
}


def authenticated():
    return bool(session.get("authenticated"))


def wait_for_slot():
    global next_request_at
    with rate_lock:
        now = time.monotonic()
        if now < next_request_at:
            time.sleep(next_request_at - now)
        next_request_at = time.monotonic() + max(0.1, REQUEST_INTERVAL)


def get_session():
    if not hasattr(thread_local, "session"):
        s = requests.Session()
        s.headers.update(HEADERS)
        thread_local.session = s
    return thread_local.session


def parse_student_id(sid):
    sid = sid.strip().upper()
    m = re.fullmatch(r"([A-Z]*\d+[A-Z]+)(\d+)", sid)
    if not m:
        raise ValueError(f"Invalid student ID: {sid}")
    return m.group(1), m.group(2)


def make_ids(start, end):
    p1, n1 = parse_student_id(start)
    p2, n2 = parse_student_id(end)
    if p1 != p2:
        raise ValueError("Start and end IDs must have the same prefix.")
    first, last = int(n1), int(n2)
    if last < first:
        raise ValueError("End ID must be greater than or equal to start ID.")
    if last - first + 1 > MAX_RANGE:
        raise ValueError(f"Maximum batch size is {MAX_RANGE} IDs.")
    width = max(len(n1), len(n2))
    return [f"{p1}{i:0{width}d}" for i in range(first, last + 1)]


def form_data_from(soup):
    data = {}
    for el in soup.select('input[type="hidden"]'):
        name = el.get("name")
        if name:
            data[name] = el.get("value", "")
    return data


def extract_name(soup):
    el = soup.find(id=NAME_ID)
    if not el:
        return ""
    return el.get("value", "").strip() if el.name == "input" else el.get_text(" ", strip=True)


def extract_fee_labels(soup):
    found = []
    for el in soup.select("label, td, span, div"):
        value = el.get_text(" ", strip=True)
        if value and "fee" in value.lower() and len(value) <= 200 and value not in found:
            found.append(value)
    return found


def lookup_one(student_id):
    s = get_session()
    last_error = ""
    for attempt in range(3):
        try:
            wait_for_slot()
            r = s.get(BASE_URL, timeout=TIMEOUT)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            data = form_data_from(soup)
            data[FIELD_STUDENT] = student_id
            button = soup.find("input", {"name": FIELD_SEARCH})
            data[FIELD_SEARCH] = button.get("value", "Search") if button else "Search"

            wait_for_slot()
            r = s.post(BASE_URL, data=data, timeout=TIMEOUT)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            name = extract_name(soup)
            fees = extract_fee_labels(soup)

            if not name and not fees:
                status = "NOT_FOUND"
            else:
                status = "BACKLOG" if any("backlog" in x.lower() for x in fees) else "NO_BACKLOG"

            return {"student_id": student_id, "name": name, "fees": " | ".join(fees), "status": status}
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < 2:
                time.sleep(2 ** attempt)

    return {"student_id": student_id, "name": "", "fees": "", "status": f"ERROR: {last_error}"}


def run_job(job_id, ids):
    with jobs_lock:
        jobs[job_id]["state"] = "running"
        jobs[job_id]["total"] = len(ids)

    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(MAX_WORKERS, len(ids)))) as pool:
        futures = {pool.submit(lookup_one, sid): sid for sid in ids}
        for future in as_completed(futures):
            try:
                row = future.result()
            except Exception as exc:
                row = {"student_id": futures[future], "name": "", "fees": "", "status": f"ERROR: {exc}"}
            results.append(row)
            with jobs_lock:
                jobs[job_id]["results"] = sorted(results, key=lambda x: (parse_student_id(x["student_id"])[0], int(parse_student_id(x["student_id"])[1])))
                jobs[job_id]["completed"] = len(results)

    with jobs_lock:
        jobs[job_id]["state"] = "done"


@app.route("/")
def index():
    return render_template("index.html", auth_required=bool(APP_PASSWORD), logged_in=authenticated())


@app.route("/login", methods=["POST"])
def login():
    if not APP_PASSWORD:
        session["authenticated"] = True
        return jsonify(ok=True)
    supplied = request.json.get("password", "")
    if supplied != APP_PASSWORD:
        return jsonify(ok=False, error="Incorrect password"), 401
    session["authenticated"] = True
    return jsonify(ok=True)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify(ok=True)


@app.route("/api/jobs", methods=["POST"])
def create_job():
    if not authenticated():
        return jsonify(error="Please sign in first."), 401
    payload = request.get_json(silent=True) or {}
    mode = payload.get("mode")
    try:
        if mode == "single":
            ids = [payload.get("student_id", "").strip().upper()]
            parse_student_id(ids[0])
        elif mode == "batch":
            ids = make_ids(payload.get("start", ""), payload.get("end", ""))
        else:
            raise ValueError("Choose single lookup or batch lookup.")
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    job_id = uuid.uuid4().hex
    with jobs_lock:
        jobs[job_id] = {"state": "queued", "total": len(ids), "completed": 0, "results": []}
    executor.submit(run_job, job_id, ids)
    return jsonify(job_id=job_id, total=len(ids))


@app.route("/api/jobs/<job_id>")
def job_status(job_id):
    if not authenticated():
        return jsonify(error="Please sign in first."), 401
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify(error="Job not found or expired."), 404
        return jsonify(job)


@app.route("/api/jobs/<job_id>/csv")
def download_csv(job_id):
    if not authenticated():
        return jsonify(error="Please sign in first."), 401
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or job["state"] != "done":
            return jsonify(error="The batch has not finished yet."), 400
        rows = list(job["results"])

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=["student_id", "name", "fees", "status"])
    writer.writeheader()
    writer.writerows(rows)
    data = io.BytesIO(output.getvalue().encode("utf-8-sig"))
    return send_file(data, mimetype="text/csv", as_attachment=True, download_name="charusat_results.csv")


if __name__ == "__main__":
    # For local testing only. Use gunicorn for deployment.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), threaded=True)
