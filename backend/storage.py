from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
RECORDS_FILE = os.path.join(DATA_DIR, "records.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")

_LOCK = threading.RLock()

DEFAULT_PER_PAGE = 50
TOKEN_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days

VALID_ROLES = {"admin", "manager", "user", "viewer"}

ROLE_DEFAULT_PERMISSIONS = {
    "admin": {
        "view_records": True,
        "run_scraper": True,
        "export_csv": True,
        "show_metrics": True,
        "show_access_pill": True,
        "manage_users": True,
        "manage_settings": True,
    },
    "manager": {
        "view_records": True,
        "run_scraper": True,
        "export_csv": True,
        "show_metrics": True,
        "show_access_pill": True,
        "manage_users": False,
        "manage_settings": False,
    },
    "user": {
        "view_records": True,
        "run_scraper": True,
        "export_csv": True,
        "show_metrics": True,
        "show_access_pill": False,
        "manage_users": False,
        "manage_settings": False,
    },
    "viewer": {
        "view_records": True,
        "run_scraper": False,
        "export_csv": False,
        "show_metrics": False,
        "show_access_pill": False,
        "manage_users": False,
        "manage_settings": False,
    },
}


def normalize_permissions(role: str, raw_perms: dict | None = None) -> dict[str, bool]:
    base = dict(ROLE_DEFAULT_PERMISSIONS.get(role, ROLE_DEFAULT_PERMISSIONS["user"]))
    if isinstance(raw_perms, dict):
        for key in base:
            if key in raw_perms:
                base[key] = bool(raw_perms[key])
    if role == "admin":
        for key in base:
            base[key] = True
    return base


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def _read_json(path: str, default):
    _ensure_data_dir()
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def _write_json(path: str, data) -> None:
    _ensure_data_dir()
    tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """Hash a password with PBKDF2-HMAC-SHA256 and a random per-user salt."""
    if not salt:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        120_000,
    ).hex()
    return digest, salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, stored_hash)


def _sanitize_user(user: dict) -> dict:
    role = user.get("role", "user")
    if role not in VALID_ROLES:
        role = "user"
    return {
        "username": user["username"],
        "full_name": user.get("full_name", user["username"]),
        "email": user.get("email", ""),
        "role": role,
        "status": user.get("status", "active"),
        "auth_provider": user.get("auth_provider", "google"),
        "permissions": normalize_permissions(role, user.get("permissions")),
        "max_records": user.get("max_records"),
        "can_paginate": bool(user.get("can_paginate", False)),
        "per_page": int(user.get("per_page") or DEFAULT_PER_PAGE),
        "created_at": user.get("created_at", ""),
        "updated_at": user.get("updated_at", ""),
    }


def init_storage() -> None:
    """Initialize JSON storage files on first run without using any database."""
    with _LOCK:
        _ensure_data_dir()
        if not os.path.exists(USERS_FILE):
            now = _now_iso()
            initial_users = {
                "users": {
                    "admin": {
                        "username": "admin",
                        "full_name": "Portal Administrator",
                        "email": "admin@quarry.local",
                        "auth_provider": "google",
                        "role": "admin",
                        "status": "active",
                        "max_records": None,
                        "can_paginate": True,
                        "per_page": DEFAULT_PER_PAGE,
                        "created_at": now,
                        "updated_at": now,
                    }
                }
            }
            _write_json(USERS_FILE, initial_users)

        if not os.path.exists(RECORDS_FILE):
            _write_json(RECORDS_FILE, {"records": [], "batches": []})

        if not os.path.exists(SETTINGS_FILE):
            _write_json(
                SETTINGS_FILE,
                {
                    "secret_key": secrets.token_hex(32),
                    "gsheet_webhook": "",
                    "google_maps_api_key": "",
                    "google_client_id": "",
                },
            )


def get_settings() -> dict:
    init_storage()
    with _LOCK:
        data = _read_json(SETTINGS_FILE, {})
        changed = False
        if not data.get("secret_key"):
            data["secret_key"] = secrets.token_hex(32)
            changed = True
        if "gsheet_webhook" not in data:
            data["gsheet_webhook"] = ""
            changed = True
        if "google_maps_api_key" not in data:
            data["google_maps_api_key"] = ""
            changed = True
        if "google_client_id" not in data:
            data["google_client_id"] = ""
            changed = True
        if changed:
            _write_json(SETTINGS_FILE, data)
        return data


def update_settings(
    gsheet_webhook: str | None = None,
    google_maps_api_key: str | None = None,
    google_client_id: str | None = None,
) -> dict:
    init_storage()
    with _LOCK:
        data = get_settings()
        if gsheet_webhook is not None:
            data["gsheet_webhook"] = gsheet_webhook.strip()
        if google_maps_api_key is not None:
            data["google_maps_api_key"] = google_maps_api_key.strip()
        if google_client_id is not None:
            data["google_client_id"] = google_client_id.strip()
        _write_json(SETTINGS_FILE, data)
        return data


# ==========================================
# STATELESS HMAC BEARER TOKENS (CORS SAFE)
# ==========================================
def create_auth_token(username: str) -> str:
    secret = get_settings()["secret_key"].encode("utf-8")
    payload = json.dumps(
        {"sub": username, "exp": int(time.time()) + TOKEN_TTL_SECONDS},
        separators=(",", ":"),
    ).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    sig = hmac.new(secret, b64_payload.encode("ascii"), hashlib.sha256).digest()
    b64_sig = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{b64_payload}.{b64_sig}"


def verify_auth_token(token: str) -> str | None:
    if not token or "." not in token:
        return None
    try:
        b64_payload, b64_sig = token.split(".", 1)
        secret = get_settings()["secret_key"].encode("utf-8")
        expected_sig = hmac.new(secret, b64_payload.encode("ascii"), hashlib.sha256).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(b64_sig, expected_b64):
            return None
        padded = b64_payload + "=" * (-len(b64_payload) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return str(payload.get("sub", "")).strip().lower() or None
    except Exception:
        return None


# ==========================================
# FILE-BASED USER AUTH & MANAGEMENT
# ==========================================
def authenticate_user(username: str, password: str) -> tuple[dict | None, str | None]:
    """Password sign-in is restricted to admin accounts only."""
    init_storage()
    uname = (username or "").strip().lower()
    if not uname or not password:
        return None, "Username and password are required."
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = data.get("users", {})
        user = users.get(uname)
        if not user and "@" in uname:
            user = next((u for u in users.values() if str(u.get("email", "")).strip().lower() == uname), None)
        if not user or not user.get("password_hash"):
            return None, "Invalid credentials or Google Sign-In is required for this account."
        if user.get("role") != "admin":
            return None, "Password sign-in is only available for admin. Please use Google Sign-In."
        if not verify_password(password, user.get("password_hash", ""), user.get("salt", "")):
            return None, "Invalid username or password."
        if user.get("status", "active") != "active":
            return None, "Your account is currently disabled. Contact an administrator."
        return _sanitize_user(user), None


def authenticate_google_email(email: str) -> tuple[dict | None, str | None]:
    init_storage()
    clean_email = (email or "").strip().lower()
    if not clean_email:
        return None, "Google account email is missing."
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = data.get("users", {})
        user = next(
            (u for u in users.values() if str(u.get("email", "")).strip().lower() == clean_email),
            None,
        )
        if not user:
            return None, "You are not added. Please contact an administrator."
        if user.get("status", "active") != "active":
            return None, "Your account is currently disabled. Contact an administrator."
        return _sanitize_user(user), None


def get_user(username: str) -> dict | None:
    init_storage()
    uname = (username or "").strip().lower()
    if not uname:
        return None
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        user = data.get("users", {}).get(uname)
        return _sanitize_user(user) if user else None


def list_users() -> list[dict]:
    init_storage()
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = [_sanitize_user(u) for u in data.get("users", {}).values()]
        users.sort(key=lambda u: (0 if u["role"] == "admin" else 1, u["username"]))
        return users


def _parse_max_records(val) -> int | None:
    if val is None or val == "" or str(val).strip().lower() in {"unlimited", "all", "none", "null"}:
        return None
    n = int(val)
    if n <= 0:
        return None
    return n


def create_user(
    full_name: str = "",
    email: str = "",
    role: str = "user",
    status: str = "active",
    max_records=50,
    can_paginate: bool = False,
    per_page: int = DEFAULT_PER_PAGE,
    permissions: dict | None = None,
) -> tuple[dict | None, str | None]:
    init_storage()
    clean_email = (email or "").strip().lower()[:120]
    if not clean_email:
        return None, "A Google email address is required."
    base = re.sub(r"[^a-z0-9_.-]+", "_", clean_email.split("@")[0]).strip("_")
    uname = (base or "user")[:28]

    role_clean = role if role in VALID_ROLES else "user"
    status_clean = "disabled" if status == "disabled" else "active"
    try:
        max_rec = _parse_max_records(max_records)
    except (TypeError, ValueError):
        return None, "Max records must be a positive number or blank for Unlimited."

    try:
        per_p = max(1, min(200, int(per_page or DEFAULT_PER_PAGE)))
    except (TypeError, ValueError):
        per_p = DEFAULT_PER_PAGE

    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = data.setdefault("users", {})
        if any(str(u.get("email", "")).strip().lower() == clean_email for u in users.values()):
            return None, f"Email '{clean_email}' is already added."
        if uname in users:
            uname = f"{uname[:25]}_{secrets.token_hex(2)}"

        now = _now_iso()
        record = {
            "username": uname,
            "full_name": (full_name or uname).strip()[:80],
            "email": clean_email,
            "auth_provider": "google",
            "role": role_clean,
            "status": status_clean,
            "permissions": normalize_permissions(role_clean, permissions),
            "max_records": max_rec,
            "can_paginate": bool(can_paginate),
            "per_page": per_p,
            "created_at": now,
            "updated_at": now,
        }
        users[uname] = record
        _write_json(USERS_FILE, data)
        return _sanitize_user(record), None


def update_user(username: str, updates: dict, acting_username: str = "") -> tuple[dict | None, str | None]:
    init_storage()
    uname = (username or "").strip().lower()
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = data.get("users", {})
        if uname not in users:
            return None, "User not found."

        user = users[uname]
        if "full_name" in updates and updates["full_name"] is not None:
            user["full_name"] = str(updates["full_name"]).strip()[:80] or uname
        if "email" in updates and updates["email"] is not None:
            new_email = str(updates["email"]).strip().lower()[:120]
            if new_email and any(
                k != uname and str(u.get("email", "")).strip().lower() == new_email
                for k, u in users.items()
            ):
                return None, f"Email '{new_email}' is already assigned to another user."
            user["email"] = new_email
        if "role" in updates and updates["role"] in VALID_ROLES:
            if uname == acting_username and updates["role"] != "admin":
                return None, "You cannot remove your own admin role."
            user["role"] = updates["role"]
        if "permissions" in updates and isinstance(updates["permissions"], dict):
            user["permissions"] = normalize_permissions(user.get("role", "user"), updates["permissions"])
        elif "role" in updates and updates["role"] in VALID_ROLES:
            user["permissions"] = normalize_permissions(user["role"])
        if "status" in updates and updates["status"] in {"active", "disabled"}:
            if uname == acting_username and updates["status"] != "active":
                return None, "You cannot disable your own account."
            user["status"] = updates["status"]
        if "max_records" in updates:
            try:
                user["max_records"] = _parse_max_records(updates["max_records"])
            except (TypeError, ValueError):
                return None, "Max records must be a positive number or blank for Unlimited."
        if "can_paginate" in updates:
            user["can_paginate"] = bool(updates["can_paginate"])
        if "per_page" in updates:
            try:
                user["per_page"] = max(1, min(200, int(updates["per_page"] or DEFAULT_PER_PAGE)))
            except (TypeError, ValueError):
                return None, "Records per page must be a valid number."
        user["updated_at"] = _now_iso()
        _write_json(USERS_FILE, data)
        return _sanitize_user(user), None


def delete_user(username: str, acting_username: str = "") -> tuple[bool, str | None]:
    init_storage()
    uname = (username or "").strip().lower()
    if uname == (acting_username or "").strip().lower():
        return False, "You cannot delete your own active account."
    with _LOCK:
        data = _read_json(USERS_FILE, {"users": {}})
        users = data.get("users", {})
        if uname not in users:
            return False, "User not found."
        del users[uname]
        _write_json(USERS_FILE, data)
        return True, None


# ==========================================
# FILE-BASED SCRIPT RECORDS & PAGINATION
# ==========================================
def _dedup_key(rec: dict) -> str:
    site = str(rec.get("Website", "")).strip().lower()
    if site and site != "not listed" and site.startswith("http"):
        netloc = urlparse(site).netloc.replace("www.", "")
        if netloc:
            return netloc
    return re.sub(r"\W+", "", str(rec.get("Business Name", "")).lower())


def save_scraped_records(new_records: list[dict], query_text: str, username: str) -> dict:
    """Save script output records into data/records.json, deduplicating by domain/name."""
    init_storage()
    now = _now_iso()
    batch_id = secrets.token_hex(6)

    normalized = []
    for r in new_records:
        item = {
            "id": secrets.token_hex(6),
            "Business Name": r.get("Business Name", ""),
            "Location": r.get("Location", ""),
            "Website": r.get("Website", "Not Listed"),
            "Phone Number": r.get("Phone Number", "Not Found"),
            "Alt Phone": r.get("Alt Phone", "None"),
            "Public Email": r.get("Public Email", "Not Found"),
            "LinkedIn": r.get("LinkedIn", "Not Found"),
            "Facebook": r.get("Facebook", "Not Found"),
            "Instagram": r.get("Instagram", "Not Found"),
            "Threads": r.get("Threads", "Not Found"),
            "Has Social": bool(r.get("Has Social", False)),
            "Search Query": query_text,
            "Batch ID": batch_id,
            "Scraped By": username,
            "Scraped At": now,
        }
        normalized.append(item)

    with _LOCK:
        data = _read_json(RECORDS_FILE, {"records": [], "batches": []})
        existing = data.get("records", [])

        seen = set()
        merged = []
        for item in normalized + existing:
            k = _dedup_key(item)
            if k and k in seen:
                continue
            if k:
                seen.add(k)
            merged.append(item)

        batches = data.get("batches", [])
        batches.insert(
            0,
            {
                "id": batch_id,
                "query": query_text,
                "created_by": username,
                "created_at": now,
                "count": len(normalized),
            },
        )
        data["records"] = merged
        data["batches"] = batches[:50]
        _write_json(RECORDS_FILE, data)

    return {"batch_id": batch_id, "added": len(normalized), "total_stored": len(merged)}


def clear_all_records() -> None:
    init_storage()
    with _LOCK:
        _write_json(RECORDS_FILE, {"records": [], "batches": []})


def _get_user_permitted_pool(user: dict) -> tuple[list[dict], int, int | None]:
    """
    Return the raw slice of records this user is allowed to access.
    Non-admin users only see records they scraped themselves.
    Enforces max_records BEFORE any filtering or pagination.
    """
    with _LOCK:
        data = _read_json(RECORDS_FILE, {"records": [], "batches": []})
        all_records = data.get("records", [])

    total_stored = len(all_records)
    if user.get("role") != "admin":
        uname = str(user.get("username", "")).strip().lower()
        all_records = [r for r in all_records if str(r.get("Scraped By", "")).strip().lower() == uname]
        total_stored = len(all_records)

    max_rec = user.get("max_records")
    if max_rec is not None:
        max_rec = int(max_rec)
        permitted = all_records[:max_rec]
    else:
        permitted = all_records
    return permitted, total_stored, max_rec


def query_user_records(
    user: dict,
    page: int = 1,
    search: str = "",
    only_social: bool = False,
    only_contact: bool = False,
    batch_id: str = "",
) -> dict:
    init_storage()
    permitted, total_stored, max_rec = _get_user_permitted_pool(user)

    filtered = permitted
    if batch_id:
        filtered = [r for r in filtered if r.get("Batch ID") == batch_id]
    if only_social:
        filtered = [r for r in filtered if r.get("Has Social")]
    if only_contact:
        filtered = [
            r
            for r in filtered
            if r.get("Phone Number", "Not Found") != "Not Found"
            or r.get("Public Email", "Not Found") != "Not Found"
        ]
    q = (search or "").strip().lower()
    if q:
        filtered = [
            r
            for r in filtered
            if q
            in " ".join(
                [
                    str(r.get("Business Name", "")),
                    str(r.get("Location", "")),
                    str(r.get("Website", "")),
                    str(r.get("Phone Number", "")),
                    str(r.get("Public Email", "")),
                    str(r.get("Search Query", "")),
                ]
            ).lower()
        ]

    per_page = int(user.get("per_page") or DEFAULT_PER_PAGE)
    can_paginate = bool(user.get("can_paginate", False))
    total_filtered = len(filtered)

    if not can_paginate:
        current_page = 1
        total_pages = 1
        page_items = filtered[:per_page]
    else:
        total_pages = max(1, math.ceil(total_filtered / per_page))
        current_page = max(1, min(int(page or 1), total_pages))
        start = (current_page - 1) * per_page
        end = start + per_page
        page_items = filtered[start:end]

    with_social = sum(1 for r in permitted if r.get("Has Social"))
    with_phone = sum(1 for r in permitted if r.get("Phone Number", "Not Found") != "Not Found")
    with_email = sum(1 for r in permitted if r.get("Public Email", "Not Found") != "Not Found")

    with _LOCK:
        batches = _read_json(RECORDS_FILE, {"batches": []}).get("batches", [])
    if user.get("role") != "admin":
        uname = str(user.get("username", "")).strip().lower()
        batches = [b for b in batches if str(b.get("created_by", "")).strip().lower() == uname]

    return {
        "records": page_items,
        "pagination": {
            "page": current_page,
            "per_page": per_page,
            "total_pages": total_pages,
            "total_filtered": total_filtered,
            "total_permitted": len(permitted),
            "total_stored": total_stored,
            "max_records": max_rec,
            "can_paginate": can_paginate,
            "is_capped": (max_rec is not None and total_stored > max_rec)
            or (not can_paginate and total_filtered > per_page),
        },
        "metrics": {
            "permitted_count": len(permitted),
            "with_social": with_social,
            "with_phone": with_phone,
            "with_email": with_email,
            "total_stored": total_stored,
        },
        "batches": batches if max_rec is None else [],
    }


def export_user_records_csv(
    user: dict,
    search: str = "",
    only_social: bool = False,
    only_contact: bool = False,
    batch_id: str = "",
) -> str:
    permitted, _, _ = _get_user_permitted_pool(user)
    filtered = permitted
    if batch_id:
        filtered = [r for r in filtered if r.get("Batch ID") == batch_id]
    if only_social:
        filtered = [r for r in filtered if r.get("Has Social")]
    if only_contact:
        filtered = [
            r
            for r in filtered
            if r.get("Phone Number", "Not Found") != "Not Found"
            or r.get("Public Email", "Not Found") != "Not Found"
        ]
    q = (search or "").strip().lower()
    if q:
        filtered = [
            r
            for r in filtered
            if q
            in " ".join(
                [
                    str(r.get("Business Name", "")),
                    str(r.get("Location", "")),
                    str(r.get("Website", "")),
                    str(r.get("Phone Number", "")),
                    str(r.get("Public Email", "")),
                    str(r.get("Search Query", "")),
                ]
            ).lower()
        ]

    if not bool(user.get("can_paginate", False)):
        per_page = int(user.get("per_page") or DEFAULT_PER_PAGE)
        filtered = filtered[:per_page]

    cols = [
        "Business Name",
        "Location",
        "Website",
        "Phone Number",
        "Alt Phone",
        "Public Email",
        "LinkedIn",
        "Facebook",
        "Instagram",
        "Threads",
        "Search Query",
        "Scraped At",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for row in filtered:
        writer.writerow(row)
    return buf.getvalue()


def get_storage_stats() -> dict:
    init_storage()
    with _LOCK:
        users_data = _read_json(USERS_FILE, {"users": {}})
        records_data = _read_json(RECORDS_FILE, {"records": [], "batches": []})
        return {
            "data_dir": DATA_DIR,
            "users_file": USERS_FILE,
            "records_file": RECORDS_FILE,
            "settings_file": SETTINGS_FILE,
            "user_count": len(users_data.get("users", {})),
            "record_count": len(records_data.get("records", [])),
            "batch_count": len(records_data.get("batches", [])),
            "users_file_bytes": os.path.getsize(USERS_FILE) if os.path.exists(USERS_FILE) else 0,
            "records_file_bytes": os.path.getsize(RECORDS_FILE) if os.path.exists(RECORDS_FILE) else 0,
        }
