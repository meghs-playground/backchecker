# CHARUSAT Student Lookup Web App

A small Flask website with a responsive results table and CSV download that works on phones.

## Features
- Single student lookup and ID-range batch lookup.
- Supports `25CE001`, `D26CE143`, `25DCE000`, and `D26DCE000`.
- Live progress polling and results table.
- Batch CSV download from the browser (including mobile browsers).
- Eight bounded lookup workers by default, persistent per-worker HTTP sessions, and a shared request-start interval.
- Optional password gate.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export APP_PASSWORD='choose-a-private-password'
export SECRET_KEY='replace-with-a-long-random-secret'
python app.py
```

Open `http://127.0.0.1:5000`.

## Deploy on Render

1. Create a private GitHub repository and push these files.
2. In Render, choose **New → Blueprint** and connect the repository.
3. Set `APP_PASSWORD` to a strong password in the service environment.
4. Deploy. Render will provide an HTTPS URL.

Do not deploy this as an unrestricted public lookup endpoint. Student names and fee-related status can be personal information; keep the password enabled and share the URL only with authorized users.

## Concurrency / portal load

`MAX_WORKERS` defaults to 8. `REQUEST_INTERVAL` defaults to 0.35 seconds between request starts globally (across all workers). These are bounded settings, not a guarantee that the portal will accept that load. If the portal returns errors, slowdowns, or blocks requests, lower `MAX_WORKERS` or increase `REQUEST_INTERVAL`. Avoid setting unlimited concurrency.

## Notes
- Job state is held in process memory. Use one Gunicorn worker as configured in the Procfile/Render blueprint; multiple app workers would not share job state.
- Jobs disappear when the service restarts or redeploys.
- This is a lightweight single-instance app, not a multi-user production job queue.
