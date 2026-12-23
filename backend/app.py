from __future__ import annotations

from functools import wraps
import os
import secrets
import threading
import time
from flask import Flask, Response, jsonify, request
import requests

import scraper
import storage

storage.init_storage()

app = Flask(__name__)

# In-memory tracker for background scrape jobs (results are persisted to backend/data/records.json)
_SCRAPE_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()


@app.after_request
def add_cors_headers(response):
    """Allow static frontends (Netlify, Vercel, GitHub Pages, local) to call this API."""
    origin = request.headers.get("Origin", "*")
    response.headers["Access-Control-Allow-Origin"] = origin or "*"
    response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
    return response


@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        return Response(status=204)
    return None


def _current_user() -> dict | None:
    auth_header = request.headers.get("Authorization", "")
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        return None
    uname = storage.verify_auth_token(token)
    if not uname:
        return None
    user = storage.get_user(uname)
    if not user or user.get("status") != "active":
        return None
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = _current_user()
        if not user:
            return jsonify({"error": "Authentication required."}), 401
        return fn(user, *args, **kwargs)

    return wrapper


def permission_required(perm_key: str):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = _current_user()
            if not user:
                return jsonify({"error": "Authentication required."}), 401
            if user.get("role") != "admin" and not user.get("permissions", {}).get(perm_key, False):
                return jsonify({"error": "You do not have permission for this action."}), 403
            return fn(user, *args, **kwargs)

        return wrapper

    return decorator


@app.route("/", methods=["GET"])
@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "service": "quarry-python-scraper-api"})


# ==========================================
# FILE-BASED AUTHENTICATION API
# ==========================================
@app.route("/api/auth/config", methods=["GET"])
def api_auth_config():
    s = storage.get_settings()
    return jsonify({"google_client_id": s.get("google_client_id", "")})


@app.route("/api/auth/google", methods=["POST"])
def api_google_login():
    payload = request.get_json(silent=True) or {}
    credential = str(payload.get("credential", "")).strip()
    if not credential:
        return jsonify({"error": "Google credential is required."}), 400

    try:
        resp = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": credential},
            timeout=8,
        )
        if resp.status_code != 200:
            return jsonify({"error": "Google token verification failed."}), 401
        info = resp.json()
    except Exception:
        return jsonify({"error": "Could not verify Google account."}), 502

    configured_cid = storage.get_settings().get("google_client_id", "").strip()
    if configured_cid and info.get("aud") != configured_cid:
        return jsonify({"error": "Google token audience mismatch."}), 401
    if str(info.get("email_verified", "")).lower() != "true":
        return jsonify({"error": "Google email is not verified."}), 401

    user, err = storage.authenticate_google_email(info.get("email", ""))
    if err:
        return jsonify({"error": err}), 403
    token = storage.create_auth_token(user["username"])
    return jsonify({"user": user, "token": token})


@app.route("/api/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    username = payload.get("username", "")
    password = payload.get("password", "")
    user, err = storage.authenticate_user(username, password)
    if err:
        return jsonify({"error": err}), 401
    token = storage.create_auth_token(user["username"])
    return jsonify({"user": user, "token": token})


@app.route("/api/logout", methods=["POST"])
def api_logout():
    return jsonify({"ok": True})


@app.route("/api/me", methods=["GET"])
@login_required
def api_me(user: dict):
    return jsonify({"user": user})


# ==========================================
# SCRIPT RECORDS & PAGINATION API
# ==========================================
@app.route("/api/records", methods=["GET"])
@permission_required("view_records")
def api_records(user: dict):
    try:
        page = int(request.args.get("page", 1))
    except ValueError:
        page = 1
    search = request.args.get("search", "")
    only_social = request.args.get("only_social", "false").lower() == "true"
    only_contact = request.args.get("only_contact", "false").lower() == "true"
    batch_id = request.args.get("batch_id", "")

    result = storage.query_user_records(
        user=user,
        page=page,
        search=search,
        only_social=only_social,
        only_contact=only_contact,
        batch_id=batch_id,
    )
    result["user"] = user
    return jsonify(result)


@app.route("/api/records/export", methods=["GET"])
@permission_required("export_csv")
def api_export_records(user: dict):
    search = request.args.get("search", "")
    only_social = request.args.get("only_social", "false").lower() == "true"
    only_contact = request.args.get("only_contact", "false").lower() == "true"
    batch_id = request.args.get("batch_id", "")

    csv_text = storage.export_user_records_csv(
        user=user,
        search=search,
        only_social=only_social,
        only_contact=only_contact,
        batch_id=batch_id,
    )
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=quarry_records.csv"},
    )


# ==========================================
# BACKGROUND SCRAPER API
# ==========================================
@app.route("/api/scrape/start", methods=["POST"])
@permission_required("run_scraper")
def api_scrape_start(user: dict):
    payload = request.get_json(silent=True) or {}
    query = str(payload.get("query", "")).strip()
    if not query:
        return jsonify({"error": "Please enter a business search query."}), 400

    try:
        max_leads = max(10, min(3000, int(payload.get("max_leads", 500))))
    except (TypeError, ValueError):
        max_leads = 500
    require_social = bool(payload.get("require_social", True))
    require_contact = bool(payload.get("require_contact", False))

    job_id = secrets.token_hex(8)
    with _JOBS_LOCK:
        _SCRAPE_JOBS[job_id] = {
            "id": job_id,
            "status": "running",
            "progress": 2,
            "message": f"Starting Quarry scraper for '{query}'...",
            "query": query,
            "user": user["username"],
            "added": 0,
            "sync_result": None,
            "error": None,
            "started_at": time.time(),
        }

    def _run():
        def _progress(pct: int, msg: str):
            with _JOBS_LOCK:
                if job_id in _SCRAPE_JOBS:
                    _SCRAPE_JOBS[job_id]["progress"] = pct
                    _SCRAPE_JOBS[job_id]["message"] = msg

        try:
            records = scraper.run_quarry_scrape(
                query=query,
                max_leads=max_leads,
                require_social=require_social,
                require_contact=require_contact,
                progress_cb=_progress,
            )
            saved = storage.save_scraped_records(records, query, user["username"])

            settings = storage.get_settings()
            sync_res = None
            if settings.get("gsheet_webhook") and records:
                sync_res = scraper.sync_leads_to_google_sheets(
                    records,
                    settings["gsheet_webhook"],
                    query,
                    user["username"],
                )

            with _JOBS_LOCK:
                _SCRAPE_JOBS[job_id].update(
                    {
                        "status": "completed",
                        "progress": 100,
                        "message": f"Saved {saved['added']:,} unique records to file storage.",
                        "added": saved["added"],
                        "total_stored": saved["total_stored"],
                        "sync_result": sync_res,
                    }
                )
        except Exception as exc:
            with _JOBS_LOCK:
                _SCRAPE_JOBS[job_id].update(
                    {
                        "status": "failed",
                        "progress": 100,
                        "message": f"Scrape failed: {exc}",
                        "error": str(exc),
                    }
                )

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"job_id": job_id}), 202


@app.route("/api/scrape/status/<job_id>", methods=["GET"])
@login_required
def api_scrape_status(user: dict, job_id: str):
    with _JOBS_LOCK:
        job = _SCRAPE_JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job not found."}), 404
    return jsonify(job)


# ==========================================
# ADMIN: FILE-BASED USER & STORAGE MANAGEMENT
# ==========================================
@app.route("/api/admin/users", methods=["GET"])
@permission_required("manage_users")
def api_admin_list_users(user: dict):
    return jsonify({"users": storage.list_users()})


@app.route("/api/admin/users", methods=["POST"])
@permission_required("manage_users")
def api_admin_create_user(user: dict):
    payload = request.get_json(silent=True) or {}
    created, err = storage.create_user(
        full_name=payload.get("full_name", ""),
        email=payload.get("email", ""),
        role=payload.get("role", "user"),
        status=payload.get("status", "active"),
        max_records=payload.get("max_records", 50),
        can_paginate=bool(payload.get("can_paginate", False)),
        per_page=int(payload.get("per_page") or storage.DEFAULT_PER_PAGE),
        permissions=payload.get("permissions"),
    )
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"user": created}), 201


@app.route("/api/admin/users/<target_username>", methods=["PATCH"])
@permission_required("manage_users")
def api_admin_update_user(user: dict, target_username: str):
    payload = request.get_json(silent=True) or {}
    updated, err = storage.update_user(target_username, payload, acting_username=user["username"])
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"user": updated})


@app.route("/api/admin/users/<target_username>", methods=["DELETE"])
@permission_required("manage_users")
def api_admin_delete_user(user: dict, target_username: str):
    ok, err = storage.delete_user(target_username, acting_username=user["username"])
    if not ok:
        return jsonify({"error": err}), 400
    return jsonify({"ok": True})


@app.route("/api/admin/storage", methods=["GET"])
@permission_required("manage_settings")
def api_admin_storage(user: dict):
    return jsonify(storage.get_storage_stats())


@app.route("/api/admin/records/clear", methods=["POST"])
@permission_required("manage_settings")
def api_admin_clear_records(user: dict):
    storage.clear_all_records()
    return jsonify({"ok": True})


@app.route("/api/admin/settings", methods=["GET", "POST"])
@permission_required("manage_settings")
def api_admin_settings(user: dict):
    if request.method == "GET":
        s = storage.get_settings()
        return jsonify(
            {
                "google_client_id": s.get("google_client_id", ""),
                "gsheet_webhook": s.get("gsheet_webhook", ""),
                "google_maps_api_key_set": bool(s.get("google_maps_api_key")),
            }
        )
    payload = request.get_json(silent=True) or {}
    s = storage.update_settings(
        gsheet_webhook=payload.get("gsheet_webhook"),
        google_maps_api_key=payload.get("google_maps_api_key"),
        google_client_id=payload.get("google_client_id"),
    )
    return jsonify(
        {
            "ok": True,
            "google_client_id": s.get("google_client_id", ""),
            "gsheet_webhook": s.get("gsheet_webhook", ""),
            "google_maps_api_key_set": bool(s.get("google_maps_api_key")),
        }
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
