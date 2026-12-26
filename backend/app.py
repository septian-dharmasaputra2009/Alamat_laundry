import json
import os
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import cmp_to_key, lru_cache, wraps

from flask import Flask, g, jsonify, request
from flask_cors import CORS
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import DuplicateKeyError
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
CORS(app)

MONGODB_URI = os.environ.get("MONGODB_URI", "")
MONGODB_DB_NAME = os.environ.get("MONGODB_DB_NAME", "daftar_alamat")

# Rate limit in-memory sederhana (cocok untuk pengujian lokal/Termux)
_RATE_BUCKETS = defaultdict(deque)


def _check_rate_limit(bucket_key: str, limit: int = 30, window_seconds: int = 60) -> bool:
    now_ts = time.time()
    q = _RATE_BUCKETS[bucket_key]
    cutoff = now_ts - window_seconds
    while q and q[0] < cutoff:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now_ts)
    return True


def _client_ip() -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or request.remote_addr or "unknown"


def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_dt().isoformat()


def parse_iso_ts(value: str):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def sanitize_text(value, max_len: int = 500) -> str:
    if value is None:
        return ""
    s = str(value)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return s.strip()[:max_len]


def normalize_category(value: str) -> str:
    s = sanitize_text(value, 80)
    return s if s else "uncategory"


def _is_digit_token(token: str) -> bool:
    return bool(token) and "0" <= token[0] <= "9"


def _is_upper_char(ch: str) -> bool:
    lower = ch.lower()
    upper = ch.upper()
    return lower != upper and ch == upper


def tokenize_sort_value(value) -> list:
    s = str(value if value is not None else "")
    tokens = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if "0" <= ch <= "9":
            j = i + 1
            while j < n and "0" <= s[j] <= "9":
                j += 1
            tokens.append(s[i:j])
            i = j
        else:
            tokens.append(ch)
            i += 1
    return tokens


def compare_natural_upper_first(a, b) -> int:
    tok_a = tokenize_sort_value(a)
    tok_b = tokenize_sort_value(b)
    max_len = min(len(tok_a), len(tok_b))
    secondary_cmp = 0

    for i in range(max_len):
        t_a = tok_a[i]
        t_b = tok_b[i]
        if t_a == t_b:
            continue

        d_a = _is_digit_token(t_a)
        d_b = _is_digit_token(t_b)

        if d_a and d_b:
            n_a = int(t_a)
            n_b = int(t_b)
            if n_a != n_b:
                return -1 if n_a < n_b else 1
            if secondary_cmp == 0:
                if len(t_a) != len(t_b):
                    secondary_cmp = -1 if len(t_a) < len(t_b) else 1
                else:
                    secondary_cmp = -1 if t_a < t_b else 1
            continue

        if d_a != d_b:
            return -1 if d_a else 1

        l_a = t_a.lower()
        l_b = t_b.lower()
        if l_a != l_b:
            return -1 if l_a < l_b else 1

        if secondary_cmp == 0:
            u_a = _is_upper_char(t_a)
            u_b = _is_upper_char(t_b)
            if u_a != u_b:
                secondary_cmp = -1 if u_a else 1
            else:
                secondary_cmp = -1 if t_a < t_b else 1

    if len(tok_a) != len(tok_b):
        return -1 if len(tok_a) < len(tok_b) else 1
    return secondary_cmp


def _compare_items_by_fields(a: dict, b: dict, primary_field: str, tie_field: str = None) -> int:
    cmp_val = compare_natural_upper_first(a.get(primary_field) or "", b.get(primary_field) or "")
    if cmp_val != 0 or not tie_field:
        return cmp_val
    return compare_natural_upper_first(a.get(tie_field) or "", b.get(tie_field) or "")


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("0062"):
        return "62" + digits[4:]
    if digits.startswith("620"):
        return "62" + digits[3:]
    if digits.startswith("0"):
        return "62" + digits[1:]
    if digits.startswith("8"):
        return "62" + digits
    return digits


def valid_phone(phone_key: str) -> bool:
    return bool(re.fullmatch(r"62[0-9]{8,13}", phone_key or ""))


def _doc_size_bytes(doc) -> int:
    try:
        return len(json.dumps(doc, default=str, ensure_ascii=False).encode("utf-8"))
    except Exception:
        return 0


def _format_size(num_bytes: int) -> str:
    kb = num_bytes / 1024.0
    if kb >= 1024.0:
        return f"{kb / 1024.0:.2f} MB"
    return f"{kb:.2f} KB"


def clean_doc(doc):
    if not doc:
        return None
    d = dict(doc)
    d.pop("_id", None)
    return d


def _ensure_indexes(db):
    db.workspaces.create_index([("id", ASCENDING)], unique=True)
    db.users.create_index([("id", ASCENDING)], unique=True)
    db.users.create_index([("username", ASCENDING)], unique=True)
    db.users.create_index([("workspace_id", ASCENDING), ("username", ASCENDING)], unique=True)
    db.sessions.create_index([("token", ASCENDING)], unique=True)
    db.addresses.create_index([("id", ASCENDING)], unique=True)
    db.addresses.create_index([("workspace_id", ASCENDING), ("phone_key", ASCENDING)], unique=True)
    db.personal_details.create_index([("key", ASCENDING)], unique=True)
    db.user_hidden_addresses.create_index(
        [("workspace_id", ASCENDING), ("user_id", ASCENDING), ("address_id", ASCENDING)],
        unique=True,
    )
    db.workspace_categories.create_index([("id", ASCENDING)], unique=True)
    db.workspace_categories.create_index(
        [("workspace_id", ASCENDING), ("name_lower", ASCENDING)],
        unique=True,
    )
    db.activity_logs.create_index([("workspace_id", ASCENDING), ("created_at", DESCENDING)])
    db.superadmins.create_index([("username", ASCENDING)], unique=True)
    db.superadmin_sessions.create_index([("token", ASCENDING)], unique=True)
    db.app_settings.create_index([("key", ASCENDING)], unique=True)


@lru_cache(maxsize=1)
def get_db():
    uri = os.environ.get("MONGODB_URI", "").strip() or MONGODB_URI
    db_name = os.environ.get("MONGODB_DB_NAME", "").strip() or MONGODB_DB_NAME
    if not uri:
        raise RuntimeError("MONGODB_URI belum diatur pada environment variable.")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    db = client[db_name]
    _ensure_indexes(db)
    return db


def _prune_old_logs(db):
    cutoff_iso = (now_dt() - timedelta(days=14)).isoformat()
    db.activity_logs.delete_many({"created_at": {"$lt": cutoff_iso}})


def log_activity(db, ws_id: str, actor_username: str, actor_role: str, action: str, detail: str):
    _prune_old_logs(db)
    db.activity_logs.insert_one(
        {
            "id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "actor_username": actor_username,
            "actor_role": actor_role,
            "action": sanitize_text(action, 80),
            "detail": sanitize_text(detail, 400),
            "created_at": now_iso(),
        }
    )


def get_registration_setting(db) -> bool:
    doc = db.app_settings.find_one({"key": "registration"})
    if doc is None:
        env_val = os.environ.get("ALLOW_PUBLIC_REGISTER", "true").strip().lower()
        enabled = env_val not in {"0", "false", "no", "off"}
        db.app_settings.update_one(
            {"key": "registration"},
            {
                "$set": {
                    "key": "registration",
                    "allow_public_register": enabled,
                    "updated_at": now_iso(),
                }
            },
            upsert=True,
        )
        return enabled
    return bool(doc.get("allow_public_register", True))


def auth_required(roles=None):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            token = header.replace("Bearer ", "", 1).strip() if header.startswith("Bearer ") else ""
            if not token:
                return jsonify({"error": "Token autentikasi diperlukan."}), 401

            db = get_db()
            sess = db.sessions.find_one({"token": token})
            if not sess:
                return jsonify({"error": "Sesi tidak valid atau sudah berakhir."}), 401

            user = db.users.find_one({"id": sess["user_id"]})
            if not user:
                return jsonify({"error": "Sesi tidak valid atau sudah berakhir."}), 401

            ws_doc = db.workspaces.find_one({"id": user["workspace_id"]})
            if ws_doc is not None and ws_doc.get("is_active", 1) in (0, False):
                return jsonify({"error": "Workspace Anda sedang dibekukan oleh Superadmin.", "code": "ACCOUNT_FROZEN"}), 403

            if not user.get("is_active", 1):
                return jsonify({"error": "Akun Anda sedang dibekukan oleh Admin.", "code": "ACCOUNT_FROZEN"}), 403

            if roles and user["role"] not in roles:
                return jsonify({"error": "Akses ditolak untuk peran ini."}), 403

            g.auth = {
                "token": sess["token"],
                "user_id": user["id"],
                "workspace_id": user["workspace_id"],
                "role": user["role"],
                "username": user["username"],
                "is_active": int(user.get("is_active", 1)),
            }
            return fn(*args, **kwargs)

        return wrapper

    return decorator


@app.get("/api/health")
def health():
    try:
        db = get_db()
        db.command("ping")
        return jsonify({"status": "ok", "mode": "mongodb-atlas"})
    except Exception as e:
        return jsonify({"status": "error", "mode": "mongodb-atlas", "detail": str(e)}), 500


@app.get("/api/auth/me")
@auth_required()
def auth_me():
    return jsonify(
        {
            "user": {
                "id": g.auth["user_id"],
                "username": g.auth["username"],
                "role": g.auth["role"],
                "workspace_id": g.auth["workspace_id"],
                "is_active": bool(g.auth["is_active"]),
            }
        }
    )


@app.post("/api/auth/register-admin")
def register_admin():
    if not _check_rate_limit(f"reg:{_client_ip()}", limit=10, window_seconds=60):
        return jsonify({"error": "Terlalu banyak percobaan. Coba lagi sebentar."}), 429

    db = get_db()
    if not get_registration_setting(db):
        return jsonify({"error": "Pendaftaran admin & workspace baru sedang ditutup oleh Superadmin."}), 403

    payload = request.get_json(silent=True) or {}
    username = sanitize_text(payload.get("username") or "", 64).lower()
    password = payload.get("password") or ""
    workspace_name = sanitize_text(payload.get("workspace_name") or "Workspace Laundry", 100)

    if len(username) < 3 or len(password) < 4:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 4 karakter."}), 400

    if db.users.find_one({"username": username}):
        return jsonify({"error": "Username sudah digunakan."}), 409

    ws_id = "ws-" + uuid.uuid4().hex[:12]
    user_id = str(uuid.uuid4())
    token = uuid.uuid4().hex
    ts = now_iso()

    try:
        db.workspaces.insert_one(
            {
                "id": ws_id,
                "name": workspace_name,
                "is_active": 1,
                "created_at": ts,
                "frozen_at": None,
            }
        )
        db.users.insert_one(
            {
                "id": user_id,
                "workspace_id": ws_id,
                "username": username,
                "password_hash": generate_password_hash(password),
                "role": "admin",
                "is_active": 1,
                "created_at": ts,
            }
        )
        db.sessions.insert_one(
            {
                "token": token,
                "user_id": user_id,
                "workspace_id": ws_id,
                "role": "admin",
                "created_at": ts,
            }
        )
    except DuplicateKeyError:
        return jsonify({"error": "Username sudah digunakan."}), 409

    return jsonify(
        {
            "token": token,
            "user": {
                "id": user_id,
                "username": username,
                "role": "admin",
                "workspace_id": ws_id,
                "is_active": True,
            },
        }
    ), 201


@app.post("/api/auth/login")
def login():
    if not _check_rate_limit(f"login:{_client_ip()}", limit=20, window_seconds=60):
        return jsonify({"error": "Terlalu banyak percobaan login. Tunggu 1 menit."}), 429

    payload = request.get_json(silent=True) or {}
    username = sanitize_text(payload.get("username") or "", 64).lower()
    password = payload.get("password") or ""

    db = get_db()
    user = db.users.find_one({"username": username})
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Username atau password salah."}), 401

    ws_doc = db.workspaces.find_one({"id": user["workspace_id"]})
    if ws_doc is not None and ws_doc.get("is_active", 1) in (0, False):
        return jsonify({"error": "Workspace Anda sedang dibekukan oleh Superadmin.", "code": "ACCOUNT_FROZEN"}), 403

    if not user.get("is_active", 1):
        return jsonify({"error": "Akun Anda sedang dibekukan oleh Admin.", "code": "ACCOUNT_FROZEN"}), 403

    token = uuid.uuid4().hex
    db.sessions.insert_one(
        {
            "token": token,
            "user_id": user["id"],
            "workspace_id": user["workspace_id"],
            "role": user["role"],
            "created_at": now_iso(),
        }
    )

    return jsonify(
        {
            "token": token,
            "user": {
                "id": user["id"],
                "username": user["username"],
                "role": user["role"],
                "workspace_id": user["workspace_id"],
                "is_active": bool(user.get("is_active", 1)),
            },
        }
    )


@app.get("/api/users")
@auth_required(roles={"admin"})
def list_users():
    db = get_db()
    rows = list(
        db.users.find(
            {"workspace_id": g.auth["workspace_id"]},
            {"_id": 0, "id": 1, "username": 1, "role": 1, "is_active": 1, "workspace_id": 1, "created_at": 1},
        )
    )
    rows.sort(key=cmp_to_key(lambda a, b: _compare_items_by_fields(a, b, "username")))
    return jsonify({"users": rows})


@app.get("/api/workspace/summary")
@auth_required(roles={"admin"})
def workspace_summary():
    ws_id = g.auth["workspace_id"]
    db = get_db()

    users_total = db.users.count_documents({"workspace_id": ws_id})
    users_active = db.users.count_documents({"workspace_id": ws_id, "is_active": {"$in": [1, True]}})
    users_frozen = max(0, users_total - users_active)

    addresses_total = db.addresses.count_documents({"workspace_id": ws_id})
    addresses_active = db.addresses.count_documents({"workspace_id": ws_id, "deleted_at": None})
    addresses_blocked = max(0, addresses_total - addresses_active)

    cat_count = db.workspace_categories.count_documents({"workspace_id": ws_id})

    usage_rows = db.addresses.find({"workspace_id": ws_id}, {"_id": 0, "category": 1})
    category_usage = defaultdict(int)
    for r in usage_rows:
        cat_name = normalize_category(r.get("category"))
        category_usage[cat_name.lower()] += 1

    return jsonify(
        {
            "users_total": int(users_total),
            "users_active": int(users_active),
            "users_frozen": int(users_frozen),
            "addresses_total": int(addresses_total),
            "addresses_active": int(addresses_active),
            "addresses_blocked": int(addresses_blocked),
            "categories_total": int(cat_count),
            "category_usage": dict(category_usage),
        }
    )


@app.post("/api/users")
@auth_required(roles={"admin"})
def create_member():
    payload = request.get_json(silent=True) or {}
    username = sanitize_text(payload.get("username") or "", 64).lower()
    password = payload.get("password") or ""
    role = sanitize_text(payload.get("role") or "karyawan", 20).lower()

    if role not in {"admin", "karyawan"}:
        return jsonify({"error": "Role harus admin atau karyawan."}), 400
    if len(username) < 3 or len(password) < 4:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 4 karakter."}), 400

    db = get_db()
    ws_id = g.auth["workspace_id"]
    if db.users.find_one({"username": username}):
        return jsonify({"error": "Username sudah digunakan."}), 409

    user_id = str(uuid.uuid4())
    ts = now_iso()
    db.users.insert_one(
        {
            "id": user_id,
            "workspace_id": ws_id,
            "username": username,
            "password_hash": generate_password_hash(password),
            "role": role,
            "is_active": 1,
            "created_at": ts,
        }
    )
    log_activity(db, ws_id, g.auth["username"], g.auth["role"], "create_user", f"Menambah akun @{username} ({role})")
    return jsonify(
        {
            "user": {
                "id": user_id,
                "username": username,
                "role": role,
                "is_active": 1,
                "workspace_id": ws_id,
                "created_at": ts,
            }
        }
    ), 201


@app.patch("/api/users/<target_user_id>")
@auth_required(roles={"admin"})
def update_member(target_user_id):
    payload = request.get_json(silent=True) or {}
    ws_id = g.auth["workspace_id"]
    db = get_db()

    target = db.users.find_one({"id": target_user_id, "workspace_id": ws_id})
    if not target:
        return jsonify({"error": "Akun tidak ditemukan di workspace ini."}), 404

    username = sanitize_text(payload.get("username") or target["username"], 64).lower()
    role = sanitize_text(payload.get("role") or target["role"], 20).lower()
    password = payload.get("password") or ""
    is_active = int(target.get("is_active", 1)) if "is_active" not in payload else (1 if payload.get("is_active") else 0)

    if len(username) < 3:
        return jsonify({"error": "Username minimal 3 karakter."}), 400
    if role not in {"admin", "karyawan"}:
        return jsonify({"error": "Role harus admin atau karyawan."}), 400
    if target_user_id == g.auth["user_id"] and is_active == 0:
        return jsonify({"error": "Anda tidak dapat membekukan akun Anda sendiri."}), 400

    if db.users.find_one({"username": username, "id": {"$ne": target_user_id}}):
        return jsonify({"error": "Username sudah digunakan."}), 409

    if target["role"] == "admin" and (role != "admin" or is_active == 0):
        active_admin_count = db.users.count_documents(
            {"workspace_id": ws_id, "role": "admin", "is_active": {"$in": [1, True]}}
        )
        if active_admin_count <= 1:
            return jsonify({"error": "Minimal harus ada 1 admin aktif di workspace."}), 400

    update_fields = {"username": username, "role": role, "is_active": is_active}
    if password:
        if len(password) < 4:
            return jsonify({"error": "Password minimal 4 karakter."}), 400
        update_fields["password_hash"] = generate_password_hash(password)

    db.users.update_one({"id": target_user_id, "workspace_id": ws_id}, {"$set": update_fields})

    if is_active == 0:
        db.sessions.delete_many({"user_id": target_user_id})
    else:
        db.sessions.update_many({"user_id": target_user_id}, {"$set": {"role": role}})

    role_label = "Admin" if role == "admin" else "Karyawan"
    status_label = "Aktif" if is_active else "Beku"
    pw_note = ", password diperbarui" if password else ""
    log_activity(
        db,
        ws_id,
        g.auth["username"],
        g.auth["role"],
        "update_user",
        f"Mengubah akun @{username} (role: {role_label}, status: {status_label}{pw_note})",
    )

    updated = db.users.find_one(
        {"id": target_user_id},
        {"_id": 0, "id": 1, "username": 1, "role": 1, "is_active": 1, "workspace_id": 1, "created_at": 1},
    )
    return jsonify({"user": updated})


@app.delete("/api/users/<target_user_id>")
@auth_required(roles={"admin"})
def delete_member(target_user_id):
    ws_id = g.auth["workspace_id"]
    db = get_db()

    target = db.users.find_one({"id": target_user_id, "workspace_id": ws_id})
    if not target:
        return jsonify({"error": "Akun tidak ditemukan di workspace ini."}), 404

    if target_user_id == g.auth["user_id"]:
        return jsonify({"error": "Anda tidak dapat menghapus akun Anda sendiri."}), 400

    if target["role"] == "admin":
        active_admin_count = db.users.count_documents(
            {"workspace_id": ws_id, "role": "admin", "is_active": {"$in": [1, True]}}
        )
        if active_admin_count <= 1 and target.get("is_active", 1):
            return jsonify({"error": "Minimal harus ada 1 admin aktif di workspace."}), 400

    db.sessions.delete_many({"user_id": target_user_id})
    db.user_hidden_addresses.delete_many({"workspace_id": ws_id, "user_id": target_user_id})
    db.personal_details.delete_many({"workspace_id": ws_id, "user_id": target_user_id})
    db.users.delete_one({"id": target_user_id, "workspace_id": ws_id})

    log_activity(
        db,
        ws_id,
        g.auth["username"],
        g.auth["role"],
        "delete_user",
        f"Menghapus akun @{target['username']} ({target['role']})",
    )
    return jsonify({"deleted": True, "user_id": target_user_id})


# ================= CATEGORIES =================
@app.get("/api/categories")
@auth_required()
def list_categories():
    ws_id = g.auth["workspace_id"]
    db = get_db()
    rows = list(
        db.workspace_categories.find(
            {"workspace_id": ws_id},
            {"_id": 0, "id": 1, "name": 1, "created_at": 1},
        )
    )

    usage_rows = db.addresses.find({"workspace_id": ws_id}, {"_id": 0, "category": 1})
    usage_counts = defaultdict(int)
    for r in usage_rows:
        usage_counts[normalize_category(r.get("category")).lower()] += 1

    cat_list = []
    for r in rows:
        item = dict(r)
        item["usage_count"] = int(usage_counts.get(sanitize_text(item["name"], 80).lower(), 0))
        cat_list.append(item)

    cat_list.sort(key=cmp_to_key(lambda a, b: _compare_items_by_fields(a, b, "name")))
    return jsonify({"categories": cat_list})


@app.post("/api/categories")
@auth_required(roles={"admin"})
def create_category():
    payload = request.get_json(silent=True) or {}
    name = sanitize_text(payload.get("name") or "", 80)
    if not name or name.lower() in {"semua", "uncategory"}:
        return jsonify({"error": "Nama kategori tidak valid."}), 400

    ws_id = g.auth["workspace_id"]
    db = get_db()
    name_lower = name.lower()
    if db.workspace_categories.find_one({"workspace_id": ws_id, "name_lower": name_lower}):
        return jsonify({"error": "Kategori sudah ada."}), 409

    cat_id = str(uuid.uuid4())
    ts = now_iso()
    db.workspace_categories.insert_one(
        {
            "id": cat_id,
            "workspace_id": ws_id,
            "name": name,
            "name_lower": name_lower,
            "created_by": g.auth["user_id"],
            "created_at": ts,
        }
    )
    log_activity(db, ws_id, g.auth["username"], g.auth["role"], "create_category", f"Menambah kategori '{name}'")
    return jsonify({"category": {"id": cat_id, "name": name, "created_at": ts, "usage_count": 0}}), 201


@app.patch("/api/categories/<category_id>")
@auth_required(roles={"admin"})
def update_category(category_id):
    payload = request.get_json(silent=True) or {}
    new_name = sanitize_text(payload.get("name") or "", 80)
    if not new_name or new_name.lower() in {"semua", "uncategory"}:
        return jsonify({"error": "Nama kategori tidak valid."}), 400

    ws_id = g.auth["workspace_id"]
    db = get_db()
    cat = db.workspace_categories.find_one({"id": category_id, "workspace_id": ws_id})
    if not cat:
        return jsonify({"error": "Kategori tidak ditemukan."}), 404

    old_name = cat["name"]
    old_name_lower = old_name.lower()
    new_name_lower = new_name.lower()

    if new_name == old_name:
        return jsonify({"error": "Nama kategori belum berubah."}), 400

    duplicate = db.workspace_categories.find_one(
        {"workspace_id": ws_id, "name_lower": new_name_lower, "id": {"$ne": category_id}}
    )
    if duplicate:
        return jsonify({"error": f"Nama kategori '{duplicate['name']}' sudah digunakan kategori lain."}), 409

    ts = now_iso()
    db.workspace_categories.update_one(
        {"id": category_id, "workspace_id": ws_id},
        {"$set": {"name": new_name, "name_lower": new_name_lower}},
    )

    matching_addrs = list(db.addresses.find({"workspace_id": ws_id}, {"_id": 0, "id": 1, "category": 1}))
    target_ids = [
        a["id"]
        for a in matching_addrs
        if sanitize_text(a.get("category") or "", 80).lower() == old_name_lower
    ]
    updated_addresses = 0
    if target_ids:
        res = db.addresses.update_many(
            {"workspace_id": ws_id, "id": {"$in": target_ids}},
            {"$set": {"category": new_name, "updated_at": ts}},
        )
        updated_addresses = int(res.modified_count or len(target_ids))

    log_activity(
        db,
        ws_id,
        g.auth["username"],
        g.auth["role"],
        "update_category",
        f"Mengubah kategori '{old_name}' menjadi '{new_name}' ({updated_addresses} alamat diperbarui)",
    )
    return jsonify(
        {
            "category": {
                "id": category_id,
                "name": new_name,
                "created_at": cat.get("created_at"),
                "usage_count": updated_addresses,
            },
            "old_name": old_name,
            "updated_addresses": updated_addresses,
        }
    )


@app.delete("/api/categories/<category_id>")
@auth_required(roles={"admin"})
def delete_category(category_id):
    ws_id = g.auth["workspace_id"]
    db = get_db()
    cat = db.workspace_categories.find_one({"id": category_id, "workspace_id": ws_id})
    if not cat:
        return jsonify({"error": "Kategori tidak ditemukan."}), 404
    db.workspace_categories.delete_one({"id": category_id, "workspace_id": ws_id})
    log_activity(db, ws_id, g.auth["username"], g.auth["role"], "delete_category", f"Menghapus kategori '{cat['name']}' dari daftar form")
    return jsonify({"deleted": True, "id": category_id})


# ================= ADDRESSES =================
@app.get("/api/addresses")
@auth_required()
def get_addresses():
    if not _check_rate_limit(f"addr:{g.auth['user_id']}", limit=60, window_seconds=60):
        return jsonify({"error": "Terlalu banyak permintaan. Coba lagi sebentar."}), 429

    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    db = get_db()

    hidden_rows = list(
        db.user_hidden_addresses.find(
            {"workspace_id": ws_id, "user_id": user_id},
            {"_id": 0, "address_id": 1},
        )
    )
    hidden_ids = [r["address_id"] for r in hidden_rows]

    addr_query = {"workspace_id": ws_id, "deleted_at": None}
    if hidden_ids:
        addr_query["id"] = {"$nin": hidden_ids}

    addr_list = list(db.addresses.find(addr_query, {"_id": 0}))
    addr_list.sort(key=cmp_to_key(lambda a, b: _compare_items_by_fields(a, b, "nama", "phone_key")))

    detail_rows = db.personal_details.find(
        {"workspace_id": ws_id, "user_id": user_id},
        {"_id": 0},
    )
    details_by_addr = {r["address_id"]: r for r in detail_rows}

    items = []
    for item in addr_list:
        item["category"] = normalize_category(item.get("category"))
        item["personal_detail"] = details_by_addr.get(item["id"])
        items.append(item)

    if request.args.get("sync") == "1":
        log_activity(db, ws_id, g.auth["username"], g.auth["role"], "sync", "Melakukan sinkronisasi data alamat")

    return jsonify({"addresses": items, "hidden_address_ids": hidden_ids})


@app.post("/api/addresses")
@auth_required()
def upsert_address():
    payload = request.get_json(silent=True) or {}
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]

    nama = sanitize_text(payload.get("nama") or "", 120)
    phone_orig = sanitize_text(payload.get("phone_original") or payload.get("phone_key") or "", 40)
    phone_key = normalize_phone(phone_orig)
    alamat = sanitize_text(payload.get("alamat_lengkap") or "", 500)
    tag = sanitize_text(payload.get("tag_daerah") or "", 100)
    category = normalize_category(payload.get("category") or "")
    maps = sanitize_text(payload.get("link_maps") or "", 400)

    if not nama or not alamat or not valid_phone(phone_key):
        return jsonify({"error": "Nama, alamat, dan nomor telepon valid wajib diisi."}), 400

    db = get_db()
    ts = now_iso()
    addr_id = sanitize_text(payload.get("id") or "", 80) or str(uuid.uuid4())

    existing = db.addresses.find_one(
        {"workspace_id": ws_id, "$or": [{"id": addr_id}, {"phone_key": phone_key}]}
    )

    main_changed = False
    if existing:
        addr_id = existing["id"]
        main_changed = (
            existing.get("phone_key") != phone_key
            or (existing.get("phone_original") or "") != phone_orig
            or (existing.get("nama") or "") != nama
            or (existing.get("tag_daerah") or "") != tag
            or normalize_category(existing.get("category")) != category
            or (existing.get("alamat_lengkap") or "") != alamat
            or (existing.get("link_maps") or "") != maps
            or existing.get("deleted_at") is not None
        )
        if main_changed:
            db.addresses.update_one(
                {"id": addr_id, "workspace_id": ws_id},
                {
                    "$set": {
                        "phone_key": phone_key,
                        "phone_original": phone_orig,
                        "nama": nama,
                        "tag_daerah": tag,
                        "category": category,
                        "alamat_lengkap": alamat,
                        "link_maps": maps,
                        "updated_at": ts,
                        "deleted_at": None,
                    }
                },
            )
            log_activity(db, ws_id, g.auth["username"], g.auth["role"], "update_address", f"Mengubah alamat '{nama}' ({phone_key})")
    else:
        db.addresses.insert_one(
            {
                "id": addr_id,
                "workspace_id": ws_id,
                "phone_key": phone_key,
                "phone_original": phone_orig,
                "nama": nama,
                "tag_daerah": tag,
                "category": category,
                "alamat_lengkap": alamat,
                "link_maps": maps,
                "created_by": user_id,
                "created_at": ts,
                "updated_at": ts,
                "deleted_at": None,
            }
        )
        log_activity(db, ws_id, g.auth["username"], g.auth["role"], "create_address", f"Menambah alamat '{nama}' ({phone_key})")

    if not existing or main_changed:
        db.user_hidden_addresses.delete_one(
            {"workspace_id": ws_id, "user_id": user_id, "address_id": addr_id}
        )

    personal = payload.get("personal_detail")
    if isinstance(personal, dict):
        p_key = f"{ws_id}::{user_id}::{addr_id}"
        db.personal_details.update_one(
            {"key": p_key},
            {
                "$set": {
                    "key": p_key,
                    "workspace_id": ws_id,
                    "user_id": user_id,
                    "address_id": addr_id,
                    "alamat_pribadi": sanitize_text(personal.get("alamat_pribadi") or "", 400),
                    "catatan_pribadi": sanitize_text(personal.get("catatan_pribadi") or "", 400),
                    "updated_at": ts,
                }
            },
            upsert=True,
        )

    row = db.addresses.find_one({"id": addr_id}, {"_id": 0})
    return jsonify({"address": row})


@app.delete("/api/addresses/<address_id>")
@auth_required()
def delete_address(address_id):
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    permanent = request.args.get("permanent") == "1"
    scope = (request.args.get("scope") or "personal").strip().lower()
    db = get_db()

    addr = db.addresses.find_one({"workspace_id": ws_id, "id": address_id}, {"_id": 0, "nama": 1})
    addr_label = addr["nama"] if addr else address_id

    if permanent:
        if g.auth["role"] != "admin":
            return jsonify({"error": "Hapus permanen hanya untuk Admin."}), 403
        db.user_hidden_addresses.delete_many({"workspace_id": ws_id, "address_id": address_id})
        db.personal_details.delete_many({"workspace_id": ws_id, "address_id": address_id})
        db.addresses.delete_one({"workspace_id": ws_id, "id": address_id})
        log_activity(db, ws_id, g.auth["username"], g.auth["role"], "delete_address", f"Menghapus permanen alamat '{addr_label}'")
        return jsonify({"deleted": True, "permanent": True})

    if scope == "team":
        if g.auth["role"] != "admin":
            return jsonify({"error": "Blokir untuk tim hanya untuk Admin."}), 403
        ts = now_iso()
        db.addresses.update_one(
            {"workspace_id": ws_id, "id": address_id},
            {"$set": {"deleted_at": ts, "updated_at": ts}},
        )
        log_activity(db, ws_id, g.auth["username"], g.auth["role"], "block_address_team", f"Memblokir alamat '{addr_label}' untuk tim")
        return jsonify({"deleted": True, "scope": "team"})

    db.user_hidden_addresses.update_one(
        {"workspace_id": ws_id, "user_id": user_id, "address_id": address_id},
        {
            "$set": {
                "workspace_id": ws_id,
                "user_id": user_id,
                "address_id": address_id,
                "hidden_at": now_iso(),
            }
        },
        upsert=True,
    )
    return jsonify({"deleted": True, "scope": "personal"})


@app.get("/api/blocked")
@auth_required()
def list_blocked():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    is_admin = g.auth["role"] == "admin"
    db = get_db()

    hidden_rows = list(
        db.user_hidden_addresses.find(
            {"workspace_id": ws_id, "user_id": user_id},
            {"_id": 0, "address_id": 1, "hidden_at": 1},
        ).sort("hidden_at", DESCENDING)
    )

    personal_rows = []
    if hidden_rows:
        hidden_ids = [h["address_id"] for h in hidden_rows]
        addr_map = {
            a["id"]: a
            for a in db.addresses.find(
                {"workspace_id": ws_id, "id": {"$in": hidden_ids}, "deleted_at": None},
                {"_id": 0},
            )
        }
        for h in hidden_rows:
            addr = addr_map.get(h["address_id"])
            if addr:
                item = dict(addr)
                item["hidden_at"] = h.get("hidden_at")
                personal_rows.append(item)

    team_rows = []
    if is_admin:
        team_rows = list(
            db.addresses.find(
                {"workspace_id": ws_id, "deleted_at": {"$ne": None}},
                {"_id": 0},
            ).sort("deleted_at", DESCENDING)
        )

    return jsonify({"personal": personal_rows, "team": team_rows})


@app.post("/api/addresses/<address_id>/restore")
@auth_required()
def restore_address(address_id):
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    payload = request.get_json(silent=True) or {}
    scope = (request.args.get("scope") or payload.get("scope") or "personal").strip().lower()
    db = get_db()

    if scope == "team":
        if g.auth["role"] != "admin":
            return jsonify({"error": "Pulihkan blokir tim hanya untuk Admin."}), 403
        addr = db.addresses.find_one({"workspace_id": ws_id, "id": address_id}, {"_id": 0, "nama": 1})
        addr_label = addr["nama"] if addr else address_id
        db.addresses.update_one(
            {"workspace_id": ws_id, "id": address_id},
            {"$set": {"deleted_at": None, "updated_at": now_iso()}},
        )
        log_activity(db, ws_id, g.auth["username"], g.auth["role"], "restore_address_team", f"Memulihkan alamat '{addr_label}' untuk tim")
        return jsonify({"restored": True, "scope": "team"})

    db.user_hidden_addresses.delete_one(
        {"workspace_id": ws_id, "user_id": user_id, "address_id": address_id}
    )
    return jsonify({"restored": True, "scope": "personal"})


@app.get("/api/activity-logs")
@auth_required(roles={"admin"})
def get_activity_logs():
    ws_id = g.auth["workspace_id"]
    db = get_db()
    _prune_old_logs(db)
    cutoff_iso = (now_dt() - timedelta(days=14)).isoformat()
    rows = list(
        db.activity_logs.find(
            {"workspace_id": ws_id, "created_at": {"$gte": cutoff_iso}},
            {"_id": 0, "id": 1, "workspace_id": 1, "actor_username": 1, "actor_role": 1, "action": 1, "detail": 1, "created_at": 1},
        )
        .sort("created_at", DESCENDING)
        .limit(2000)
    )
    return jsonify({"logs": rows})


@app.get("/api/backup/export")
@auth_required()
def export_backup():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    db = get_db()

    addresses = list(db.addresses.find({"workspace_id": ws_id}, {"_id": 0}))
    personal_details = list(
        db.personal_details.find({"workspace_id": ws_id, "user_id": user_id}, {"_id": 0})
    )
    categories = list(
        db.workspace_categories.find({"workspace_id": ws_id}, {"_id": 0, "id": 1, "name": 1})
    )

    return jsonify(
        {
            "app": "DaftarAlamat",
            "version": 2,
            "exported_at": now_iso(),
            "workspace_id": ws_id,
            "addresses": addresses,
            "personal_details": personal_details,
            "categories": categories,
        }
    )


def _merge_workspace_backup(db, ws_id: str, actor_user_id: str, payload: dict, allow_categories: bool = False):
    if payload.get("app") != "DaftarAlamat" or not isinstance(payload.get("addresses"), list):
        return None, ("Format file backup tidak dikenali.", 400)

    existing_rows = list(db.addresses.find({"workspace_id": ws_id}, {"_id": 0}))
    by_phone = {r["phone_key"]: r for r in existing_rows}

    added = 0
    skipped_existing = 0
    skipped_invalid = 0
    phone_to_local_id = {}

    for incoming in payload["addresses"]:
        if not isinstance(incoming, dict):
            skipped_invalid += 1
            continue
        phone = normalize_phone(incoming.get("phone_key") or incoming.get("phone_original"))
        if not valid_phone(phone):
            skipped_invalid += 1
            continue

        inc_created = sanitize_text(incoming.get("created_at") or now_iso(), 60)
        inc_ts = parse_iso_ts(inc_created)

        if phone in by_phone:
            local_item = by_phone[phone]
            phone_to_local_id[phone] = local_item["id"]
            local_ts = parse_iso_ts(local_item.get("created_at"))
            if inc_ts is not None and (local_ts is None or inc_ts < local_ts):
                db.addresses.update_one(
                    {"id": local_item["id"], "workspace_id": ws_id},
                    {
                        "$set": {
                            "nama": sanitize_text(incoming.get("nama") or local_item["nama"], 120),
                            "tag_daerah": sanitize_text(incoming.get("tag_daerah") or local_item.get("tag_daerah", ""), 100),
                            "category": normalize_category(incoming.get("category") or local_item.get("category", "")),
                            "alamat_lengkap": sanitize_text(incoming.get("alamat_lengkap") or local_item.get("alamat_lengkap", ""), 500),
                            "link_maps": sanitize_text(incoming.get("link_maps") or local_item.get("link_maps", ""), 400),
                            "created_at": inc_created,
                            "updated_at": now_iso(),
                            "deleted_at": None,
                        }
                    },
                )
            skipped_existing += 1
            continue

        new_id = str(uuid.uuid4())
        doc = {
            "id": new_id,
            "workspace_id": ws_id,
            "phone_key": phone,
            "phone_original": sanitize_text(incoming.get("phone_original") or phone, 40),
            "nama": sanitize_text(incoming.get("nama") or "Tanpa Nama", 120),
            "tag_daerah": sanitize_text(incoming.get("tag_daerah") or "", 100),
            "category": normalize_category(incoming.get("category") or ""),
            "alamat_lengkap": sanitize_text(incoming.get("alamat_lengkap") or "", 500),
            "link_maps": sanitize_text(incoming.get("link_maps") or "", 400),
            "created_by": actor_user_id,
            "created_at": inc_created,
            "updated_at": now_iso(),
            "deleted_at": None,
        }
        db.addresses.insert_one(doc)
        by_phone[phone] = doc
        phone_to_local_id[phone] = new_id
        added += 1

    incoming_addr_by_id = {a.get("id"): a for a in payload["addresses"] if isinstance(a, dict) and a.get("id")}
    for detail in payload.get("personal_details") or []:
        if not isinstance(detail, dict):
            continue
        src_addr = incoming_addr_by_id.get(detail.get("address_id"))
        if not src_addr:
            continue
        phone = normalize_phone(src_addr.get("phone_key") or src_addr.get("phone_original"))
        target_addr_id = phone_to_local_id.get(phone)
        if not target_addr_id:
            continue

        p_key = f"{ws_id}::{actor_user_id}::{target_addr_id}"
        if not db.personal_details.find_one({"key": p_key}):
            db.personal_details.insert_one(
                {
                    "key": p_key,
                    "workspace_id": ws_id,
                    "user_id": actor_user_id,
                    "address_id": target_addr_id,
                    "alamat_pribadi": sanitize_text(detail.get("alamat_pribadi") or "", 400),
                    "catatan_pribadi": sanitize_text(detail.get("catatan_pribadi") or "", 400),
                    "updated_at": now_iso(),
                }
            )

    added_categories = 0
    if allow_categories and isinstance(payload.get("categories"), list):
        existing_cat_lowers = {
            r["name_lower"]
            for r in db.workspace_categories.find({"workspace_id": ws_id}, {"_id": 0, "name_lower": 1})
        }
        for incoming_cat in payload.get("categories") or []:
            raw_name = incoming_cat if isinstance(incoming_cat, str) else (incoming_cat.get("name") if isinstance(incoming_cat, dict) else "")
            cat_name = sanitize_text(raw_name or "", 80)
            if not cat_name or cat_name.lower() in {"semua", "uncategory"}:
                continue
            cat_lower = cat_name.lower()
            if cat_lower in existing_cat_lowers:
                continue
            db.workspace_categories.insert_one(
                {
                    "id": str(uuid.uuid4()),
                    "workspace_id": ws_id,
                    "name": cat_name,
                    "name_lower": cat_lower,
                    "created_by": actor_user_id,
                    "created_at": now_iso(),
                }
            )
            existing_cat_lowers.add(cat_lower)
            added_categories += 1

    return {
        "added": added,
        "added_categories": added_categories,
        "skipped_existing": skipped_existing,
        "skipped_invalid": skipped_invalid,
    }, None


@app.post("/api/backup/merge")
@auth_required()
def merge_backup():
    if not _check_rate_limit(f"restore:{g.auth['user_id']}", limit=10, window_seconds=60):
        return jsonify({"error": "Terlalu banyak permintaan restore. Coba lagi sebentar."}), 429

    payload = request.get_json(silent=True) or {}
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    db = get_db()

    result, err = _merge_workspace_backup(
        db,
        ws_id,
        user_id,
        payload,
        allow_categories=(g.auth["role"] == "admin"),
    )
    if err:
        return jsonify({"error": err[0]}), err[1]

    log_activity(
        db,
        ws_id,
        g.auth["username"],
        g.auth["role"],
        "restore",
        f"Restore/merge backup: +{result['added']} baru, {result['skipped_existing']} sudah ada, {result['skipped_invalid']} invalid",
    )
    return jsonify(result)


# ================= SUPERADMIN (Mobile-First Accordion UI) =================
SUPERADMIN_HTML = """<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Superadmin — Daftar Alamat</title>
  <style>
    :root {
      --bg: #f1f5f9;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #1d4ed8;
      --primary-bg: #eff6ff;
      --primary-hover: #1e40af;
      --danger: #dc2626;
      --danger-bg: #fef2f2;
      --warn: #b45309;
      --warn-bg: #fffbeb;
      --ok: #15803d;
      --ok-bg: #f0fdf4;
      --radius: 14px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 12px;
      line-height: 1.4;
      -webkit-tap-highlight-color: transparent;
    }
    .wrap { max-width: 920px; margin: 0 auto; padding-bottom: 32px; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px;
      box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
      margin-bottom: 12px;
    }
    .hidden { display: none !important; }
    .auth-box { max-width: 400px; margin: 40px auto; padding: 20px; }
    h1 { margin: 0; font-size: 18px; letter-spacing: -0.02em; }
    p.muted { margin: 3px 0 0; color: var(--muted); font-size: 12px; }
    label.field { display: block; font-size: 12px; font-weight: 600; margin: 10px 0 4px; }
    input.field, select.field {
      width: 100%;
      padding: 9px 11px;
      border: 1px solid var(--border);
      border-radius: 10px;
      font-size: 14px;
      background: #fff;
      color: var(--text);
      font-family: inherit;
    }
    button {
      border: 0;
      border-radius: 10px;
      padding: 7px 11px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      transition: background .15s, transform .1s, opacity .15s;
      font-family: inherit;
    }
    button:active { transform: scale(0.97); }
    .btn-primary { background: var(--primary); color: #fff; width: 100%; margin-top: 14px; padding: 11px; font-size: 14px; }
    .btn-primary:hover { background: var(--primary-hover); }
    .btn-ghost { background: var(--primary-bg); color: var(--primary); }
    .btn-ghost:hover { background: #dbeafe; }
    .btn-ghost.active { background: var(--primary); color: #fff; }
    .btn-neutral { background: #f1f5f9; color: var(--text); border: 1px solid var(--border); }
    .btn-neutral:hover { background: #e2e8f0; }
    .btn-danger { background: var(--danger-bg); color: var(--danger); border: 1px solid #fecaca; }
    .btn-danger:hover { background: #fee2e2; }
    .btn-danger-solid { background: var(--danger); color: #fff; }
    .btn-ok { background: var(--ok-bg); color: var(--ok); border: 1px solid #bbf7d0; }
    .btn-icon { width: 36px; height: 36px; padding: 0; border-radius: 10px; flex-shrink: 0; }
    .btn-icon svg { width: 17px; height: 17px; stroke-width: 2; }
    .btn-icon-sm { width: 32px; height: 32px; padding: 0; border-radius: 8px; flex-shrink: 0; }
    .btn-icon-sm svg { width: 15px; height: 15px; stroke-width: 2; }
    .err { color: var(--danger); font-size: 12px; margin-top: 10px; min-height: 16px; }
    .switch-wrap { display: inline-flex; align-items: center; gap: 7px; flex-shrink: 0; cursor: pointer; }
    .switch { position: relative; display: inline-block; width: 42px; height: 24px; margin: 0; flex-shrink: 0; }
    .switch input { opacity: 0; width: 0; height: 0; }
    .slider { position: absolute; inset: 0; background: #cbd5e1; border-radius: 999px; transition: background .2s; cursor: pointer; }
    .slider:before { content: ""; position: absolute; height: 18px; width: 18px; left: 3px; bottom: 3px; background: #fff; border-radius: 50%; box-shadow: 0 1px 3px rgba(0, 0, 0, .2); transition: transform .2s; }
    .switch input:checked + .slider { background: var(--ok); }
    .switch input:checked + .slider:before { transform: translateX(18px); }
    .switch.switch-sm { width: 36px; height: 20px; }
    .switch.switch-sm .slider:before { height: 14px; width: 14px; left: 3px; bottom: 3px; }
    .switch.switch-sm input:checked + .slider:before { transform: translateX(16px); }
    .status-text { font-size: 11px; font-weight: 700; letter-spacing: 0.01em; min-width: 28px; }
    .status-text.on { color: var(--ok); }
    .status-text.off { color: var(--danger); }
    .topbar { display: flex; flex-direction: column; gap: 12px; }
    .topbar-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .topbar-icons { display: flex; align-items: center; gap: 6px; }
    .reg-bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; background: #f8fafc; border: 1px solid var(--border); padding: 9px 12px; border-radius: 12px; }
    .reg-title { font-size: 12px; font-weight: 700; }
    .reg-sub { font-size: 11px; color: var(--muted); }
    .stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin-bottom: 12px; }
    .stat-card { background: var(--card); border: 1px solid var(--border); border-top: 3px solid var(--primary); border-radius: 12px; padding: 10px 6px; text-align: center; box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03); min-width: 0; }
    .stat-card.stat-users { border-top-color: #0284c7; }
    .stat-card.stat-addr { border-top-color: #16a34a; }
    .stat-card.stat-frozen { border-top-color: var(--danger); }
    .stat-label { color: var(--muted); font-size: clamp(10px, 2.5vw, 12px); font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .stat-val { font-size: clamp(18px, 4.5vw, 24px); font-weight: 800; margin-top: 2px; font-variant-numeric: tabular-nums; color: var(--text); }
    .stat-val.frozen { color: var(--danger); }
    .section-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
    .section-title { font-size: 14px; font-weight: 700; }
    select.sort-select { padding: 6px 10px; border: 1px solid var(--border); border-radius: 10px; font-size: 12px; background: #fff; color: var(--text); font-family: inherit; }
    .ws-list { display: flex; flex-direction: column; gap: 10px; }
    .ws-item { border: 1px solid var(--border); border-radius: 12px; background: #fff; overflow: hidden; transition: border-color .15s; }
    .ws-item.is-frozen { border-color: #fecaca; background: #fffafa; }
    .ws-header { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 11px 12px; }
    .ws-toggle-btn { flex: 1; min-width: 0; background: transparent; padding: 0; justify-content: flex-start; text-align: left; border-radius: 0; }
    .ws-main { min-width: 0; flex: 1; }
    .ws-name { font-size: 14px; font-weight: 700; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ws-meta { margin-top: 2px; font-size: 11.5px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
    .ws-right { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
    .chev { width: 16px; height: 16px; color: var(--muted); transition: transform .18s ease; cursor: pointer; }
    .ws-item.open .chev { transform: rotate(180deg); }
    .ws-body { display: none; border-top: 1px solid var(--border); background: #f8fafc; padding: 12px; }
    .ws-item.open .ws-body { display: block; }
    .detail-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-bottom: 12px; font-size: 12px; }
    .detail-box { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; min-width: 0; }
    .detail-k { color: var(--muted); font-size: 11px; }
    .detail-v { font-weight: 700; margin-top: 2px; word-break: break-word; display: flex; align-items: center; justify-content: space-between; gap: 6px; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }
    .ws-action-bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 10px; border-top: 1px dashed var(--border); }
    .ws-action-group { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; overflow-x: auto; }
    .action-label { display: none; font-size: 12px; }
    .v-divider { width: 1px; height: 22px; background: var(--border); margin: 0 2px; flex-shrink: 0; }
    .ws-users-inline { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border); }
    .ws-users-inline-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
    .ws-users-inline-title { font-size: 12.5px; font-weight: 700; color: var(--text); }
    .user-list { display: flex; flex-direction: column; gap: 8px; }
    .user-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 12px; background: #fff; }
    .user-row.is-frozen { background: #fffafa; border-color: #fecaca; }
    .user-info { min-width: 0; flex: 1; }
    .user-top { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .user-name { font-size: 13.5px; font-weight: 700; color: var(--text); }
    .role-chip { font-size: 10px; font-weight: 700; padding: 2px 7px; border-radius: 999px; text-transform: capitalize; }
    .role-admin { background: #eef2ff; color: var(--primary); }
    .role-karyawan { background: #f1f5f9; color: #475569; }
    .user-sub { font-size: 11px; color: var(--muted); margin-top: 2px; }
    .user-controls { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
    .modal-backdrop { position: fixed; inset: 0; background: rgba(15, 23, 42, 0.5); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 50; }
    .modal-card { max-width: 420px; width: 100%; max-height: 90vh; overflow-y: auto; margin: 0; padding: 18px; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
    .toast { position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%); background: #0f172a; color: #fff; padding: 9px 16px; border-radius: 999px; font-size: 12px; font-weight: 600; box-shadow: 0 8px 20px rgba(0,0,0,0.2); z-index: 100; opacity: 0; pointer-events: none; transition: opacity .2s ease; }
    .toast.show { opacity: 1; }
    @media (min-width: 720px) {
      body { padding: 20px; }
      .card { padding: 16px 20px; margin-bottom: 14px; }
      .topbar { flex-direction: row; align-items: center; justify-content: space-between; }
      .topbar-head { flex: 1; }
      .detail-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
      .stats { gap: 12px; margin-bottom: 14px; }
      .stat-card { padding: 14px 12px; }
      h1 { font-size: 20px; }
      .btn-action-responsive { width: auto; padding: 0 12px; }
      .action-label { display: inline; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div id="auth-card" class="card auth-box">
      <h1 id="auth-title">Superadmin</h1>
      <p id="auth-desc" class="muted">Memeriksa status akun superadmin...</p>
      <form id="auth-form">
        <label class="field" for="sa-username">Username</label>
        <input class="field" id="sa-username" required minlength="3" autocomplete="username" />
        <label class="field" for="sa-password">Password</label>
        <input class="field" id="sa-password" type="password" required minlength="6" autocomplete="current-password" />
        <button id="sa-submit" class="btn-primary" type="submit">Masuk</button>
        <div id="auth-err" class="err"></div>
      </form>
    </div>

    <div id="dash-card" class="hidden">
      <div class="card topbar">
        <div class="topbar-head">
          <div>
            <h1>Panel Superadmin</h1>
            <p class="muted">Kelola workspace &amp; akun lebih ringkas.</p>
          </div>
          <div class="topbar-icons">
            <button type="button" class="btn-ghost btn-icon" id="btn-refresh" title="Refresh data" aria-label="Refresh data">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                <path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" />
              </svg>
            </button>
            <button type="button" class="btn-danger btn-icon" id="btn-logout" title="Keluar" aria-label="Keluar">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><polyline points="16 17 21 12 16 7" /><line x1="21" y1="12" x2="9" y2="12" />
              </svg>
            </button>
          </div>
        </div>

        <div class="reg-bar">
          <div>
            <div class="reg-title">Registrasi Publik</div>
            <div class="reg-sub" id="reg-sub">Pendaftaran admin baru diizinkan</div>
          </div>
          <label class="switch-wrap" aria-label="Toggle registrasi publik">
            <span id="reg-label" class="status-text on">ON</span>
            <span class="switch">
              <input type="checkbox" id="reg-switch" />
              <span class="slider"></span>
            </span>
          </label>
        </div>
      </div>

      <div class="stats">
        <div class="stat-card">
          <div class="stat-label">Workspace</div>
          <div class="stat-val" id="c-ws">0</div>
        </div>
        <div class="stat-card stat-users">
          <div class="stat-label">Akun</div>
          <div class="stat-val" id="c-users">0</div>
        </div>
        <div class="stat-card stat-addr">
          <div class="stat-label">Alamat</div>
          <div class="stat-val" id="c-addr">0</div>
        </div>
        <div class="stat-card stat-frozen">
          <div class="stat-label">Beku</div>
          <div class="stat-val frozen" id="c-frozen">0</div>
        </div>
      </div>

      <div class="card">
        <div class="section-bar">
          <span class="section-title">Daftar Workspace</span>
          <select id="sort-select" class="sort-select">
            <option value="most">Pemakaian Terbanyak</option>
            <option value="least">Pemakaian Tersedikit</option>
            <option value="newest">Terbaru</option>
            <option value="oldest">Terlama</option>
          </select>
        </div>
        <div id="ws-list" class="ws-list"></div>
      </div>
    </div>
  </div>

  <input type="file" id="sa-restore-input" accept="application/json,.json" class="hidden" />

  <div id="confirm-modal" class="modal-backdrop hidden">
    <div class="card modal-card">
      <h2 id="confirm-title" style="margin:0 0 8px;font-size:16px;">Konfirmasi</h2>
      <p class="muted" id="confirm-text" style="font-size:13px;">Yakin ingin melanjutkan?</p>
      <div class="modal-actions">
        <button type="button" class="btn-neutral" id="btn-cancel-del">Batal</button>
        <button type="button" class="btn-danger-solid" id="btn-confirm-del">Ya, Lanjutkan</button>
      </div>
    </div>
  </div>

  <div id="edit-user-modal" class="modal-backdrop hidden">
    <div class="card modal-card">
      <h2 style="margin:0 0 6px;font-size:16px;">Ubah Akun</h2>
      <input type="hidden" id="eu-id" />
      <input type="hidden" id="eu-ws-id" />
      <label class="field" for="eu-username">Username</label>
      <input class="field" id="eu-username" />
      <label class="field" for="eu-role">Role</label>
      <select class="field" id="eu-role"><option value="karyawan">Karyawan</option><option value="admin">Admin</option></select>
      <label class="field" for="eu-active">Status</label>
      <select class="field" id="eu-active"><option value="1">Aktif</option><option value="0">Beku</option></select>
      <label class="field" for="eu-password">Password Baru (opsional)</label>
      <input class="field" id="eu-password" type="password" placeholder="Kosongkan jika tidak diubah" />
      <div class="modal-actions">
        <button type="button" class="btn-neutral" onclick="document.getElementById('edit-user-modal').classList.add('hidden')">Batal</button>
        <button type="button" class="btn-ok" id="btn-save-eu">Simpan</button>
      </div>
    </div>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    const TOKEN_KEY = "sa_token";
    let token = localStorage.getItem(TOKEN_KEY) || "";
    let needsRegister = false;
    let pendingAction = null;
    let cancelAction = null;
    let restoreTargetWs = null;
    let toastTimer = null;
    let workspacesCache = [];
    const expandedWs = new Set();
    const expandedUsersWs = new Set();
    const wsUsersCache = {};
    const $ = id => document.getElementById(id);

    function showToast(msg) {
      const el = $("toast");
      el.textContent = msg;
      el.classList.add("show");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => el.classList.remove("show"), 2200);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        ...opts,
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: "Bearer " + token } : {}),
          ...(opts.headers || {})
        }
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "Gagal memproses permintaan.");
      return data;
    }

    function esc(v) {
      return String(v ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;" }[c]));
    }

    function fmtDate(iso) {
      if (!iso) return "-";
      try { return new Date(iso).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }); }
      catch { return iso; }
    }

    function copyText(text) {
      navigator.clipboard?.writeText(text).catch(() => {});
      showToast("ID disalin: " + text);
    }

    function openConfirm(title, text, onConfirm, onCancel, confirmLabel = "Ya, Lanjutkan") {
      $("confirm-title").textContent = title;
      $("confirm-text").textContent = text;
      $("btn-confirm-del").textContent = confirmLabel;
      pendingAction = onConfirm;
      cancelAction = onCancel || null;
      $("confirm-modal").classList.remove("hidden");
    }

    async function checkStatus() {
      const st = await api("/api/superadmin/status");
      needsRegister = !st.initialized;
      setRegUI(Boolean(st.allow_public_register));
      if (!token) return showAuth();
      try { await loadOverview(); showDash(); }
      catch { token = ""; localStorage.removeItem(TOKEN_KEY); showAuth(); }
    }

    function showAuth() {
      $("dash-card").classList.add("hidden");
      $("auth-card").classList.remove("hidden");
      $("auth-title").textContent = needsRegister ? "Daftar Superadmin (1x)" : "Login Superadmin";
      $("auth-desc").textContent = needsRegister ? "Buat akun superadmin pertama." : "Masuk khusus pemilik aplikasi.";
      $("sa-submit").textContent = needsRegister ? "Buat Akun Superadmin" : "Masuk";
    }
    function showDash() { $("auth-card").classList.add("hidden"); $("dash-card").classList.remove("hidden"); }

    function setRegUI(enabled) {
      $("reg-switch").checked = enabled;
      const lbl = $("reg-label");
      lbl.textContent = enabled ? "ON" : "OFF";
      lbl.className = "status-text " + (enabled ? "on" : "off");
      $("reg-sub").textContent = enabled ? "Pendaftaran admin baru diizinkan" : "Pendaftaran admin baru ditutup";
    }

    function toggleCard(wsId) {
      if (expandedWs.has(wsId)) expandedWs.delete(wsId);
      else expandedWs.add(wsId);
      renderWorkspaces();
    }

    async function toggleUsersPanel(wsId) {
      if (expandedUsersWs.has(wsId)) {
        expandedUsersWs.delete(wsId);
        renderWorkspaces();
        return;
      }
      expandedUsersWs.add(wsId);
      expandedWs.add(wsId);
      renderWorkspaces();
      try {
        const data = await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/users`);
        wsUsersCache[wsId] = data.users || [];
        renderWorkspaces();
      } catch (err) {
        showToast("Gagal memuat akun: " + err.message);
      }
    }

    async function refreshWsUsers(wsId) {
      if (!expandedUsersWs.has(wsId)) return;
      const data = await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/users`);
      wsUsersCache[wsId] = data.users || [];
      renderWorkspaces();
    }

    async function loadOverview() {
      const sort = $("sort-select").value || "most";
      const data = await api("/api/superadmin/overview?sort=" + encodeURIComponent(sort));
      setRegUI(Boolean(data.allow_public_register));
      $("c-ws").textContent = data.counts.workspaces;
      $("c-users").textContent = data.counts.users;
      $("c-addr").textContent = data.counts.addresses;
      $("c-frozen").textContent = data.counts.frozen_workspaces;
      workspacesCache = data.workspaces || [];
      renderWorkspaces();
    }

    function renderWorkspaces() {
      const rows = workspacesCache;
      if (!rows.length) {
        $("ws-list").innerHTML = `<div class="muted" style="text-align:center;padding:18px;">Belum ada workspace.</div>`;
        return;
      }

      $("ws-list").innerHTML = rows.map(w => {
        const active = Boolean(w.is_active);
        const isOpen = expandedWs.has(w.id);
        const isUsersOpen = expandedUsersWs.has(w.id);
        const owner = w.owner_admin || (w.admins && w.admins[0]) || "-";
        const adminsAll = (w.admins || []).join(", ") || "-";
        const usersList = wsUsersCache[w.id];

        let usersHtml = "";
        if (isUsersOpen) {
          const inner = !Array.isArray(usersList)
            ? `<div class="muted" style="text-align:center;padding:10px;">Memuat daftar akun...</div>`
            : usersList.length
              ? usersList.map(u => {
                  const uActive = u.is_active !== 0 && u.is_active !== false;
                  const safeUserJson = JSON.stringify({ ...u, ws_id: w.id }).replace(/'/g, "&#39;");
                  return `
                    <div class="user-row ${!uActive ? "is-frozen" : ""}">
                      <div class="user-info">
                        <div class="user-top">
                          <span class="user-name">@${esc(u.username)}</span>
                          <span class="role-chip ${u.role === "admin" ? "role-admin" : "role-karyawan"}">${esc(u.role)}</span>
                        </div>
                        <div class="user-sub">Status: <strong style="color:${uActive ? "var(--ok)" : "var(--danger)"};">${uActive ? "Aktif" : "Beku"}</strong></div>
                      </div>
                      <div class="user-controls">
                        <label class="switch switch-sm" title="Aktif / Beku">
                          <input type="checkbox" ${uActive ? "checked" : ""} onchange="toggleUserActive('${esc(w.id)}', '${esc(u.id)}', this.checked)" />
                          <span class="slider"></span>
                        </label>
                        <button type="button" class="btn-ghost btn-icon-sm" onclick='openEditUser(${safeUserJson})' title="Ubah Akun">
                          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" /><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
                          </svg>
                        </button>
                        <button type="button" class="btn-danger btn-icon-sm" onclick="askDeleteUser('${esc(w.id)}', '${esc(u.id)}', '${esc(u.username)}')" title="Hapus Akun">
                          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                            <polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6" /><path d="M14 11v6" />
                          </svg>
                        </button>
                      </div>
                    </div>
                  `;
                }).join("")
              : `<div class="muted" style="text-align:center;padding:10px;">Tidak ada akun.</div>`;

          usersHtml = `
            <div class="ws-users-inline">
              <div class="ws-users-inline-head">
                <span class="ws-users-inline-title">Akun di ${esc(w.name)} (${Array.isArray(usersList) ? usersList.length : w.user_count})</span>
                <button type="button" class="btn-neutral" style="padding:4px 9px;font-size:11px;" onclick="toggleUsersPanel('${esc(w.id)}')">Tutup</button>
              </div>
              <div class="user-list">${inner}</div>
            </div>
          `;
        }

        return `
          <div class="ws-item ${isOpen ? "open" : ""} ${!active ? "is-frozen" : ""}" data-ws-card="${esc(w.id)}">
            <div class="ws-header">
              <button type="button" class="ws-toggle-btn" onclick="toggleCard('${esc(w.id)}')">
                <div class="ws-main">
                  <div class="ws-name">${esc(w.name)}</div>
                  <div class="ws-meta">
                    <span>@${esc(owner)}</span>
                    <span>•</span>
                    <span>${w.address_count} alamat</span>
                    <span>•</span>
                    <span>${esc(w.size_label || "0.00 KB")}</span>
                  </div>
                </div>
              </button>
              <div class="ws-right">
                <label class="switch-wrap" title="Status Workspace">
                  <span class="status-text ${active ? "on" : "off"}">${active ? "ON" : "OFF"}</span>
                  <span class="switch switch-sm">
                    <input type="checkbox" ${active ? "checked" : ""} onchange="onWsSwitchChange('${esc(w.id)}', '${esc(w.name)}', this.checked)" />
                    <span class="slider"></span>
                  </span>
                </label>
                <svg class="chev" onclick="toggleCard('${esc(w.id)}')" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="6 9 12 15 18 9" />
                </svg>
              </div>
            </div>

            <div class="ws-body">
              <div class="detail-grid">
                <div class="detail-box">
                  <div class="detail-k">Akun / Admin</div>
                  <div class="detail-v">${w.user_count} akun (${esc(adminsAll)})</div>
                </div>
                <div class="detail-box">
                  <div class="detail-k">Total Alamat</div>
                  <div class="detail-v">${w.address_count} data</div>
                </div>
                <div class="detail-box">
                  <div class="detail-k">Dibuat</div>
                  <div class="detail-v">${esc(fmtDate(w.created_at))}</div>
                </div>
                <div class="detail-box">
                  <div class="detail-k">ID Workspace</div>
                  <div class="detail-v">
                    <span class="mono">${esc(w.id)}</span>
                    <button type="button" class="btn-neutral btn-icon-sm" style="width:26px;height:26px;" onclick="copyText('${esc(w.id)}')" title="Salin ID">
                      <svg style="width:13px;height:13px;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                        <rect x="9" y="9" width="13" height="13" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                      </svg>
                    </button>
                  </div>
                </div>
              </div>

              <div class="ws-action-bar">
                <div class="ws-action-group">
                  <button type="button" class="btn-ghost btn-icon btn-action-responsive ${isUsersOpen ? "active" : ""}" onclick="toggleUsersPanel('${esc(w.id)}')" title="Kelola Akun">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" />
                    </svg>
                    <span class="action-label">Akun</span>
                  </button>
                  <button type="button" class="btn-neutral btn-icon btn-action-responsive" onclick="exportWs('${esc(w.id)}')" title="Backup">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" />
                    </svg>
                    <span class="action-label">Backup</span>
                  </button>
                  <button type="button" class="btn-neutral btn-icon btn-action-responsive" onclick="triggerRestoreWs('${esc(w.id)}')" title="Restore">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" />
                    </svg>
                    <span class="action-label">Restore</span>
                  </button>
                </div>

                <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
                  <div class="v-divider"></div>
                  <button type="button" class="btn-danger btn-icon btn-action-responsive" onclick="askDeleteWs('${esc(w.id)}', '${esc(w.name)}')" title="Hapus Workspace">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
                      <polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6" /><path d="M14 11v6" /><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
                    </svg>
                    <span class="action-label">Hapus</span>
                  </button>
                </div>
              </div>
              ${usersHtml}
            </div>
          </div>
        `;
      }).join("");
    }

    function onWsSwitchChange(wsId, wsName, checked) {
      if (!checked) {
        openConfirm(
          "Bekukan Workspace?",
          `Workspace "${wsName}" dan seluruh akun di dalamnya akan dinonaktifkan sementara.`,
          async () => {
            await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/freeze`, { method: "POST" });
            await loadOverview();
            await refreshWsUsers(wsId);
            showToast(`"${wsName}" dibekukan`);
          },
          () => renderWorkspaces(),
          "Bekukan"
        );
      } else {
        (async () => {
          try {
            await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/unfreeze`, { method: "POST" });
            await loadOverview();
            await refreshWsUsers(wsId);
            showToast(`"${wsName}" diaktifkan kembali`);
          } catch (err) {
            renderWorkspaces();
            showToast("Gagal: " + err.message);
          }
        })();
      }
    }

    function openEditUser(u) {
      $("eu-id").value = u.id;
      $("eu-ws-id").value = u.ws_id || "";
      $("eu-username").value = u.username;
      $("eu-role").value = u.role;
      $("eu-active").value = (u.is_active === 0 || u.is_active === false) ? "0" : "1";
      $("eu-password").value = "";
      $("edit-user-modal").classList.remove("hidden");
    }

    $("btn-save-eu").addEventListener("click", async () => {
      const id = $("eu-id").value;
      const wsId = $("eu-ws-id").value;
      const body = {
        username: $("eu-username").value.trim().toLowerCase(),
        role: $("eu-role").value,
        is_active: $("eu-active").value === "1",
      };
      const pw = $("eu-password").value;
      if (pw) body.password = pw;
      try {
        await api(`/api/superadmin/users/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });
        $("edit-user-modal").classList.add("hidden");
        await loadOverview();
        if (wsId) await refreshWsUsers(wsId);
        showToast("Perubahan akun disimpan");
      } catch (err) {
        showToast("Gagal: " + err.message);
      }
    });

    async function toggleUserActive(wsId, id, active) {
      try {
        await api(`/api/superadmin/users/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ is_active: active }) });
        await refreshWsUsers(wsId);
        showToast(active ? "Akun diaktifkan" : "Akun dibekukan");
      } catch (err) {
        await refreshWsUsers(wsId);
        showToast("Gagal: " + err.message);
      }
    }

    function askDeleteUser(wsId, id, username) {
      openConfirm(
        "Hapus Akun?",
        `Hapus permanen akun @${username}?`,
        async () => {
          await api(`/api/superadmin/users/${encodeURIComponent(id)}`, { method: "DELETE" });
          await loadOverview();
          await refreshWsUsers(wsId);
          showToast(`@${username} dihapus`);
        },
        null,
        "Hapus"
      );
    }

    async function exportWs(wsId) {
      try {
        const data = await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/backup`);
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `backup-${wsId}.json`;
        a.click();
        URL.revokeObjectURL(url);
        showToast(`Backup ${wsId} diunduh`);
      } catch (err) {
        showToast("Backup gagal: " + err.message);
      }
    }

    function triggerRestoreWs(wsId) {
      restoreTargetWs = wsId;
      $("sa-restore-input").value = "";
      $("sa-restore-input").click();
    }

    $("sa-restore-input").addEventListener("change", async e => {
      const file = e.target.files[0];
      if (!file || !restoreTargetWs) return;
      try {
        const payload = JSON.parse(await file.text());
        const res = await api(`/api/superadmin/workspaces/${encodeURIComponent(restoreTargetWs)}/restore`, {
          method: "POST",
          body: JSON.stringify(payload)
        });
        showToast(`Restore selesai: +${res.added} baru, ${res.skipped_existing} ada`);
        await loadOverview();
      } catch (err) {
        showToast("Restore gagal: " + err.message);
      }
    });

    function askDeleteWs(wsId, name) {
      openConfirm(
        "Hapus Workspace?",
        `Hapus permanen workspace "${name}" (${wsId}) beserta seluruh data?`,
        async () => {
          await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}`, { method: "DELETE" });
          expandedWs.delete(wsId);
          expandedUsersWs.delete(wsId);
          delete wsUsersCache[wsId];
          await loadOverview();
          showToast(`Workspace "${name}" dihapus`);
        },
        null,
        "Hapus"
      );
    }

    $("btn-cancel-del").addEventListener("click", () => {
      $("confirm-modal").classList.add("hidden");
      if (cancelAction) cancelAction();
      pendingAction = null;
      cancelAction = null;
    });
    $("btn-confirm-del").addEventListener("click", async () => {
      const fn = pendingAction;
      pendingAction = null;
      cancelAction = null;
      $("confirm-modal").classList.add("hidden");
      if (fn) await fn();
    });

    $("auth-form").addEventListener("submit", async e => {
      e.preventDefault();
      $("auth-err").textContent = "";
      try {
        const path = needsRegister ? "/api/superadmin/register" : "/api/superadmin/login";
        const data = await api(path, {
          method: "POST",
          body: JSON.stringify({ username: $("sa-username").value.trim().toLowerCase(), password: $("sa-password").value })
        });
        token = data.token;
        localStorage.setItem(TOKEN_KEY, token);
        await loadOverview();
        showDash();
      } catch (err) { $("auth-err").textContent = err.message; }
    });

    $("reg-switch").addEventListener("change", async e => {
      try {
        const data = await api("/api/superadmin/settings/registration", {
          method: "POST",
          body: JSON.stringify({ allow_public_register: e.target.checked })
        });
        setRegUI(Boolean(data.allow_public_register));
        showToast(data.allow_public_register ? "Registrasi publik dibuka" : "Registrasi publik ditutup");
      } catch (err) {
        e.target.checked = !e.target.checked;
        showToast("Gagal: " + err.message);
      }
    });

    $("sort-select").addEventListener("change", loadOverview);
    $("btn-refresh").addEventListener("click", async () => {
      await loadOverview();
      for (const wsId of expandedUsersWs) {
        await refreshWsUsers(wsId);
      }
      showToast("Data diperbarui");
    });
    $("btn-logout").addEventListener("click", async () => {
      try { await api("/api/superadmin/logout", { method: "POST" }); } catch {}
      token = "";
      localStorage.removeItem(TOKEN_KEY);
      await checkStatus();
    });

    checkStatus().catch(err => { $("auth-desc").textContent = "Gagal memuat status: " + err.message; });
  </script>
</body>
</html>
"""


def superadmin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header.replace("Bearer ", "", 1).strip() if header.startswith("Bearer ") else ""
        if not token:
            return jsonify({"error": "Token superadmin diperlukan."}), 401
        db = get_db()
        sess = db.superadmin_sessions.find_one({"token": token})
        if not sess:
            return jsonify({"error": "Sesi superadmin tidak valid."}), 401
        sa = db.superadmins.find_one({"id": sess["superadmin_id"]})
        if not sa:
            return jsonify({"error": "Akun superadmin tidak ditemukan."}), 401
        g.superadmin = {"id": sa["id"], "username": sa["username"], "token": token}
        return fn(*args, **kwargs)

    return wrapper


@app.get("/superadmin")
def superadmin_page():
    return SUPERADMIN_HTML, 200, {"Content-Type": "text/html; charset=utf-8"}


@app.get("/api/superadmin/status")
def superadmin_status():
    db = get_db()
    cnt = db.superadmins.count_documents({})
    return jsonify(
        {
            "initialized": cnt > 0,
            "allow_public_register": get_registration_setting(db),
        }
    )


@app.post("/api/superadmin/register")
def superadmin_register():
    db = get_db()
    if db.superadmins.count_documents({}) > 0:
        return jsonify({"error": "Akun superadmin sudah terdaftar dan terkunci permanen."}), 403
    payload = request.get_json(silent=True) or {}
    username = sanitize_text(payload.get("username") or "", 64).lower()
    password = payload.get("password") or ""
    if len(username) < 3 or len(password) < 6:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 6 karakter."}), 400
    sa_id = "sa-" + uuid.uuid4().hex[:12]
    token = uuid.uuid4().hex
    ts = now_iso()
    db.superadmins.insert_one(
        {
            "id": sa_id,
            "username": username,
            "password_hash": generate_password_hash(password),
            "created_at": ts,
        }
    )
    db.superadmin_sessions.insert_one(
        {
            "token": token,
            "superadmin_id": sa_id,
            "created_at": ts,
        }
    )
    return jsonify({"token": token, "user": {"id": sa_id, "username": username}}), 201


@app.post("/api/superadmin/login")
def superadmin_login():
    if not _check_rate_limit(f"salogin:{_client_ip()}", limit=15, window_seconds=60):
        return jsonify({"error": "Terlalu banyak percobaan login."}), 429
    payload = request.get_json(silent=True) or {}
    username = sanitize_text(payload.get("username") or "", 64).lower()
    password = payload.get("password") or ""
    db = get_db()
    sa = db.superadmins.find_one({"username": username})
    if not sa or not check_password_hash(sa["password_hash"], password):
        return jsonify({"error": "Username atau password superadmin salah."}), 401
    token = uuid.uuid4().hex
    db.superadmin_sessions.insert_one(
        {
            "token": token,
            "superadmin_id": sa["id"],
            "created_at": now_iso(),
        }
    )
    return jsonify({"token": token, "user": {"id": sa["id"], "username": sa["username"]}})


@app.post("/api/superadmin/logout")
@superadmin_required
def superadmin_logout():
    db = get_db()
    db.superadmin_sessions.delete_one({"token": g.superadmin["token"]})
    return jsonify({"ok": True})


@app.post("/api/superadmin/settings/registration")
@superadmin_required
def superadmin_set_registration():
    payload = request.get_json(silent=True) or {}
    enabled = bool(payload.get("allow_public_register"))
    db = get_db()
    db.app_settings.update_one(
        {"key": "registration"},
        {
            "$set": {
                "key": "registration",
                "allow_public_register": enabled,
                "updated_at": now_iso(),
            }
        },
        upsert=True,
    )
    return jsonify({"allow_public_register": enabled})


@app.get("/api/superadmin/overview")
@superadmin_required
def superadmin_overview():
    sort_mode = (request.args.get("sort") or "most").strip().lower()
    db = get_db()
    workspaces = list(db.workspaces.find({}, {"_id": 0}))
    users = list(db.users.find({}, {"_id": 0}))
    addresses = list(db.addresses.find({}, {"_id": 0}))
    details = list(db.personal_details.find({}, {"_id": 0}))
    logs = list(db.activity_logs.find({}, {"_id": 0}))

    users_by_ws = defaultdict(list)
    size_by_ws = defaultdict(int)
    addr_count_by_ws = defaultdict(int)

    for w in workspaces:
        size_by_ws[w["id"]] += _doc_size_bytes(w)
    for u in users:
        users_by_ws[u["workspace_id"]].append(u)
        size_by_ws[u["workspace_id"]] += _doc_size_bytes(u)
    for a in addresses:
        ws = a.get("workspace_id")
        addr_count_by_ws[ws] += 1
        size_by_ws[ws] += _doc_size_bytes(a)
    for d in details:
        size_by_ws[d.get("workspace_id")] += _doc_size_bytes(d)
    for l in logs:
        size_by_ws[l.get("workspace_id")] += _doc_size_bytes(l)

    items = []
    frozen_count = 0
    for w in workspaces:
        ws_id = w["id"]
        is_active = w.get("is_active", 1)
        active_bool = is_active is not False and is_active != 0
        if not active_bool:
            frozen_count += 1
        ws_users = sorted(users_by_ws.get(ws_id, []), key=lambda x: x.get("created_at") or "")
        admins = [u["username"] for u in ws_users if u.get("role") == "admin"]
        owner_admin = admins[0] if admins else (ws_users[0]["username"] if ws_users else "")
        u_cnt = len(ws_users)
        a_cnt = addr_count_by_ws.get(ws_id, 0)
        b_size = size_by_ws.get(ws_id, 0)
        items.append(
            {
                "id": ws_id,
                "name": w.get("name") or ws_id,
                "is_active": active_bool,
                "created_at": w.get("created_at") or "",
                "owner_admin": owner_admin,
                "admins": admins,
                "user_count": u_cnt,
                "address_count": a_cnt,
                "size_bytes": b_size,
                "size_label": _format_size(b_size),
                "usage_score": u_cnt + a_cnt,
            }
        )

    if sort_mode == "least":
        items.sort(key=lambda x: (x["usage_score"], x["address_count"], x["created_at"]))
    elif sort_mode == "newest":
        items.sort(key=lambda x: x["created_at"], reverse=True)
    elif sort_mode == "oldest":
        items.sort(key=lambda x: x["created_at"])
    else:
        items.sort(key=lambda x: (x["usage_score"], x["address_count"], x["created_at"]), reverse=True)

    return jsonify(
        {
            "allow_public_register": get_registration_setting(db),
            "counts": {
                "workspaces": len(items),
                "users": len(users),
                "addresses": len(addresses),
                "frozen_workspaces": frozen_count,
            },
            "workspaces": items,
        }
    )


@app.get("/api/superadmin/workspaces/<ws_id>/users")
@superadmin_required
def superadmin_ws_users(ws_id):
    db = get_db()
    rows = list(
        db.users.find(
            {"workspace_id": ws_id},
            {"_id": 0, "id": 1, "username": 1, "role": 1, "is_active": 1, "workspace_id": 1, "created_at": 1},
        ).sort("username", ASCENDING)
    )
    return jsonify({"users": rows})


@app.patch("/api/superadmin/users/<target_user_id>")
@superadmin_required
def superadmin_update_user(target_user_id):
    payload = request.get_json(silent=True) or {}
    db = get_db()
    target = db.users.find_one({"id": target_user_id})
    if not target:
        return jsonify({"error": "Akun tidak ditemukan."}), 404

    username = sanitize_text(payload.get("username") or target["username"], 64).lower()
    role = sanitize_text(payload.get("role") or target["role"], 20).lower()
    password = payload.get("password") or ""
    is_active = int(target.get("is_active", 1)) if "is_active" not in payload else (1 if payload.get("is_active") else 0)

    if len(username) < 3 or role not in {"admin", "karyawan"}:
        return jsonify({"error": "Data akun tidak valid."}), 400
    if db.users.find_one({"username": username, "id": {"$ne": target_user_id}}):
        return jsonify({"error": "Username sudah digunakan."}), 409

    update_fields = {"username": username, "role": role, "is_active": is_active}
    if password:
        if len(password) < 4:
            return jsonify({"error": "Password minimal 4 karakter."}), 400
        update_fields["password_hash"] = generate_password_hash(password)

    db.users.update_one({"id": target_user_id}, {"$set": update_fields})
    if is_active == 0:
        db.sessions.delete_many({"user_id": target_user_id})
    return jsonify({"ok": True})


@app.delete("/api/superadmin/users/<target_user_id>")
@superadmin_required
def superadmin_delete_user(target_user_id):
    db = get_db()
    if not db.users.find_one({"id": target_user_id}):
        return jsonify({"error": "Akun tidak ditemukan."}), 404
    db.sessions.delete_many({"user_id": target_user_id})
    db.user_hidden_addresses.delete_many({"user_id": target_user_id})
    db.personal_details.delete_many({"user_id": target_user_id})
    db.users.delete_one({"id": target_user_id})
    return jsonify({"deleted": True, "user_id": target_user_id})


@app.get("/api/superadmin/workspaces/<ws_id>/backup")
@superadmin_required
def superadmin_backup_workspace(ws_id):
    db = get_db()
    if not db.workspaces.find_one({"id": ws_id}):
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    addresses = list(db.addresses.find({"workspace_id": ws_id}, {"_id": 0}))
    personal_details = list(db.personal_details.find({"workspace_id": ws_id}, {"_id": 0}))
    categories = list(db.workspace_categories.find({"workspace_id": ws_id}, {"_id": 0, "id": 1, "name": 1}))
    return jsonify(
        {
            "app": "DaftarAlamat",
            "version": 2,
            "exported_at": now_iso(),
            "workspace_id": ws_id,
            "addresses": addresses,
            "personal_details": personal_details,
            "categories": categories,
        }
    )


@app.post("/api/superadmin/workspaces/<ws_id>/restore")
@superadmin_required
def superadmin_restore_workspace(ws_id):
    db = get_db()
    if not db.workspaces.find_one({"id": ws_id}):
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    payload = request.get_json(silent=True) or {}
    result, err = _merge_workspace_backup(db, ws_id, g.superadmin["id"], payload, allow_categories=True)
    if err:
        return jsonify({"error": err[0]}), err[1]
    return jsonify(result)


@app.post("/api/superadmin/workspaces/<ws_id>/freeze")
@superadmin_required
def superadmin_freeze_workspace(ws_id):
    db = get_db()
    if not db.workspaces.find_one({"id": ws_id}):
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    db.workspaces.update_one({"id": ws_id}, {"$set": {"is_active": 0, "frozen_at": now_iso()}})
    db.users.update_many({"workspace_id": ws_id}, {"$set": {"is_active": 0}})
    db.sessions.delete_many({"workspace_id": ws_id})
    return jsonify({"ok": True, "workspace_id": ws_id, "is_active": False})


@app.post("/api/superadmin/workspaces/<ws_id>/unfreeze")
@superadmin_required
def superadmin_unfreeze_workspace(ws_id):
    db = get_db()
    if not db.workspaces.find_one({"id": ws_id}):
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    db.workspaces.update_one({"id": ws_id}, {"$set": {"is_active": 1, "frozen_at": None}})
    db.users.update_many({"workspace_id": ws_id}, {"$set": {"is_active": 1}})
    return jsonify({"ok": True, "workspace_id": ws_id, "is_active": True})


@app.delete("/api/superadmin/workspaces/<ws_id>")
@superadmin_required
def superadmin_delete_workspace(ws_id):
    db = get_db()
    if not db.workspaces.find_one({"id": ws_id}):
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    db.user_hidden_addresses.delete_many({"workspace_id": ws_id})
    db.personal_details.delete_many({"workspace_id": ws_id})
    db.addresses.delete_many({"workspace_id": ws_id})
    db.workspace_categories.delete_many({"workspace_id": ws_id})
    db.activity_logs.delete_many({"workspace_id": ws_id})
    db.sessions.delete_many({"workspace_id": ws_id})
    db.users.delete_many({"workspace_id": ws_id})
    db.workspaces.delete_one({"id": ws_id})
    return jsonify({"deleted": True, "workspace_id": ws_id})


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
