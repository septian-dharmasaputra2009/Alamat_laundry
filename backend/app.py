import os
import re
import uuid
from datetime import datetime, timezone
from functools import lru_cache, wraps

from flask import Flask, g, jsonify, request
from flask_cors import CORS
from pymongo import ASCENDING, DESCENDING, MongoClient
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
CORS(app)

MONGODB_URI = os.environ.get("MONGODB_URI", "")
MONGODB_DB_NAME = os.environ.get("MONGODB_DB_NAME", "daftar_alamat")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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


@lru_cache(maxsize=1)
def get_db():
    uri = os.environ.get("MONGODB_URI", "").strip() or MONGODB_URI
    db_name = os.environ.get("MONGODB_DB_NAME", "").strip() or MONGODB_DB_NAME
    if not uri:
        raise RuntimeError("MONGODB_URI belum diatur pada environment variable.")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    db = client[db_name]

    # Index untuk memastikan keunikan dan performa query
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
    return db


def clean_doc(doc):
    if not doc:
        return None
    d = dict(doc)
    d.pop("_id", None)
    return d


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
        return jsonify({"status": "ok", "mode": "mongodb-vercel"})
    except Exception as e:
        return jsonify({"status": "error", "mode": "mongodb-vercel", "detail": str(e)}), 500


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
    db_check = get_db()
    if not get_registration_setting(db_check):
        return jsonify({"error": "Pendaftaran admin & workspace baru sedang ditutup oleh Superadmin."}), 403

    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip().lower()
    password = payload.get("password") or ""
    workspace_name = (payload.get("workspace_name") or "Workspace Laundry").strip()

    if len(username) < 3 or len(password) < 4:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 4 karakter."}), 400

    db = get_db()
    if db.users.find_one({"username": username}):
        return jsonify({"error": "Username sudah digunakan."}), 409

    ws_id = "ws-" + uuid.uuid4().hex[:12]
    user_id = str(uuid.uuid4())
    token = uuid.uuid4().hex
    ts = now_iso()

    db.workspaces.insert_one({"id": ws_id, "name": workspace_name, "created_at": ts})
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
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip().lower()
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
    rows = db.users.find(
        {"workspace_id": g.auth["workspace_id"]},
        {"_id": 0, "id": 1, "username": 1, "role": 1, "is_active": 1, "workspace_id": 1, "created_at": 1},
    ).sort("username", ASCENDING)
    return jsonify({"users": list(rows)})


@app.post("/api/users")
@auth_required(roles={"admin"})
def create_member():
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip().lower()
    password = payload.get("password") or ""
    role = (payload.get("role") or "karyawan").strip().lower()

    if role not in {"admin", "karyawan"}:
        return jsonify({"error": "Role harus admin atau karyawan."}), 400
    if len(username) < 3 or len(password) < 4:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 4 karakter."}), 400

    db = get_db()
    ws_id = g.auth["workspace_id"]
    if db.users.find_one({"workspace_id": ws_id, "username": username}):
        return jsonify({"error": "Username sudah ada di workspace ini."}), 409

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
    return jsonify(
        {
            "user": {
                "id": user_id,
                "username": username,
                "role": role,
                "is_active": 1,
                "workspace_id": ws_id,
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

    username = (payload.get("username") or target["username"]).strip().lower()
    role = (payload.get("role") or target["role"]).strip().lower()
    password = payload.get("password") or ""
    is_active = int(target.get("is_active", 1)) if "is_active" not in payload else (1 if payload.get("is_active") else 0)

    if len(username) < 3:
        return jsonify({"error": "Username minimal 3 karakter."}), 400
    if role not in {"admin", "karyawan"}:
        return jsonify({"error": "Role harus admin atau karyawan."}), 400

    if target_user_id == g.auth["user_id"] and is_active == 0:
        return jsonify({"error": "Anda tidak dapat membekukan akun Anda sendiri."}), 400

    if db.users.find_one({"workspace_id": ws_id, "username": username, "id": {"$ne": target_user_id}}):
        return jsonify({"error": "Username sudah digunakan di workspace ini."}), 409

    if target["role"] == "admin" and (role != "admin" or is_active == 0):
        active_admin_count = db.users.count_documents(
            {"workspace_id": ws_id, "role": "admin", "is_active": 1}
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

    updated = db.users.find_one(
        {"id": target_user_id},
        {"_id": 0, "id": 1, "username": 1, "role": 1, "is_active": 1, "workspace_id": 1, "created_at": 1},
    )
    return jsonify({"user": updated})


@app.get("/api/addresses")
@auth_required()
def get_addresses():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    db = get_db()

    hidden_rows = list(
        db.user_hidden_addresses.find(
            {"workspace_id": ws_id, "user_id": user_id},
            {"_id": 0, "address_id": 1, "hidden_at": 1},
        )
    )
    hidden_ids = [r["address_id"] for r in hidden_rows]

    addr_query = {"workspace_id": ws_id, "deleted_at": None}
    if hidden_ids:
        addr_query["id"] = {"$nin": hidden_ids}

    addr_rows = list(db.addresses.find(addr_query, {"_id": 0}))
    addr_rows.sort(key=lambda x: (x.get("nama") or "").lower())

    detail_rows = db.personal_details.find(
        {"workspace_id": ws_id, "user_id": user_id},
        {"_id": 0},
    )
    details_by_addr = {r["address_id"]: r for r in detail_rows}

    items = []
    for r in addr_rows:
        item = dict(r)
        item["personal_detail"] = details_by_addr.get(r["id"])
        items.append(item)

    return jsonify({"addresses": items, "hidden_address_ids": hidden_ids})


@app.post("/api/addresses")
@auth_required()
def upsert_address():
    payload = request.get_json(silent=True) or {}
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]

    nama = (payload.get("nama") or "").strip()
    phone_orig = (payload.get("phone_original") or payload.get("phone_key") or "").strip()
    phone_key = normalize_phone(phone_orig)
    alamat = (payload.get("alamat_lengkap") or "").strip()
    tag = (payload.get("tag_daerah") or "").strip()
    maps = (payload.get("link_maps") or "").strip()

    if not nama or not alamat or not valid_phone(phone_key):
        return jsonify({"error": "Nama, alamat, dan nomor telepon valid wajib diisi."}), 400

    db = get_db()
    ts = now_iso()
    addr_id = (payload.get("id") or "").strip() or str(uuid.uuid4())

    existing = db.addresses.find_one(
        {"workspace_id": ws_id, "$or": [{"id": addr_id}, {"phone_key": phone_key}]}
    )

    if existing:
        addr_id = existing["id"]
        db.addresses.update_one(
            {"id": addr_id, "workspace_id": ws_id},
            {
                "$set": {
                    "phone_key": phone_key,
                    "phone_original": phone_orig,
                    "nama": nama,
                    "tag_daerah": tag,
                    "alamat_lengkap": alamat,
                    "link_maps": maps,
                    "updated_at": ts,
                    "deleted_at": None,
                }
            },
        )
    else:
        db.addresses.insert_one(
            {
                "id": addr_id,
                "workspace_id": ws_id,
                "phone_key": phone_key,
                "phone_original": phone_orig,
                "nama": nama,
                "tag_daerah": tag,
                "alamat_lengkap": alamat,
                "link_maps": maps,
                "created_by": user_id,
                "created_at": ts,
                "updated_at": ts,
                "deleted_at": None,
            }
        )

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
                    "alamat_pribadi": (personal.get("alamat_pribadi") or "").strip(),
                    "catatan_pribadi": (personal.get("catatan_pribadi") or "").strip(),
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

    if permanent:
        if g.auth["role"] != "admin":
            return jsonify({"error": "Hapus permanen hanya untuk Admin."}), 403
        db.user_hidden_addresses.delete_many({"workspace_id": ws_id, "address_id": address_id})
        db.personal_details.delete_many({"workspace_id": ws_id, "address_id": address_id})
        db.addresses.delete_one({"workspace_id": ws_id, "id": address_id})
        return jsonify({"deleted": True, "permanent": True})

    if scope == "team":
        if g.auth["role"] != "admin":
            return jsonify({"error": "Blokir untuk tim hanya untuk Admin."}), 403
        ts = now_iso()
        db.addresses.update_one(
            {"workspace_id": ws_id, "id": address_id},
            {"$set": {"deleted_at": ts, "updated_at": ts}},
        )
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
            {"_id": 0},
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
        db.addresses.update_one(
            {"workspace_id": ws_id, "id": address_id},
            {"$set": {"deleted_at": None, "updated_at": now_iso()}},
        )
        return jsonify({"restored": True, "scope": "team"})

    db.user_hidden_addresses.delete_one(
        {"workspace_id": ws_id, "user_id": user_id, "address_id": address_id}
    )
    return jsonify({"restored": True, "scope": "personal"})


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

    return jsonify(
        {
            "app": "DaftarAlamat",
            "version": 1,
            "exported_at": now_iso(),
            "workspace_id": ws_id,
            "addresses": addresses,
            "personal_details": personal_details,
        }
    )


@app.post("/api/backup/merge")
@auth_required()
def merge_backup():
    payload = request.get_json(silent=True) or {}
    if payload.get("app") != "DaftarAlamat" or not isinstance(payload.get("addresses"), list):
        return jsonify({"error": "Format file backup tidak dikenali."}), 400

    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    db = get_db()

    existing_rows = list(db.addresses.find({"workspace_id": ws_id}, {"_id": 0}))
    by_phone = {r["phone_key"]: r for r in existing_rows}

    added = 0
    skipped_existing = 0
    skipped_invalid = 0
    phone_to_local_id = {}

    for incoming in payload["addresses"]:
        phone = normalize_phone(incoming.get("phone_key") or incoming.get("phone_original"))
        if not valid_phone(phone):
            skipped_invalid += 1
            continue

        inc_created = incoming.get("created_at") or now_iso()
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
                            "nama": (incoming.get("nama") or local_item["nama"]).strip(),
                            "tag_daerah": (incoming.get("tag_daerah") or local_item["tag_daerah"]).strip(),
                            "alamat_lengkap": (incoming.get("alamat_lengkap") or local_item["alamat_lengkap"]).strip(),
                            "link_maps": (incoming.get("link_maps") or local_item["link_maps"]).strip(),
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
            "phone_original": (incoming.get("phone_original") or phone).strip(),
            "nama": (incoming.get("nama") or "Tanpa Nama").strip(),
            "tag_daerah": (incoming.get("tag_daerah") or "").strip(),
            "alamat_lengkap": (incoming.get("alamat_lengkap") or "").strip(),
            "link_maps": (incoming.get("link_maps") or "").strip(),
            "created_by": user_id,
            "created_at": inc_created,
            "updated_at": now_iso(),
            "deleted_at": None,
        }
        db.addresses.insert_one(doc)
        by_phone[phone] = doc
        phone_to_local_id[phone] = new_id
        added += 1

    incoming_addr_by_id = {a.get("id"): a for a in payload["addresses"] if a.get("id")}
    for detail in payload.get("personal_details") or []:
        src_addr = incoming_addr_by_id.get(detail.get("address_id"))
        if not src_addr:
            continue
        phone = normalize_phone(src_addr.get("phone_key") or src_addr.get("phone_original"))
        target_addr_id = phone_to_local_id.get(phone)
        if not target_addr_id:
            continue

        p_key = f"{ws_id}::{user_id}::{target_addr_id}"
        if not db.personal_details.find_one({"key": p_key}):
            db.personal_details.insert_one(
                {
                    "key": p_key,
                    "workspace_id": ws_id,
                    "user_id": user_id,
                    "address_id": target_addr_id,
                    "alamat_pribadi": (detail.get("alamat_pribadi") or "").strip(),
                    "catatan_pribadi": (detail.get("catatan_pribadi") or "").strip(),
                    "updated_at": now_iso(),
                }
            )

    return jsonify(
        {
            "added": added,
            "skipped_existing": skipped_existing,
            "skipped_invalid": skipped_invalid,
        }
    )




# ================= SUPERADMIN COLLECTIONS & SETTINGS =================
SUPERADMIN_HTML = """<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Superadmin — Daftar Alamat</title>
  <style>
    :root {
      --bg: #f4f6fb;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #1d4ed8;
      --primary-hover: #1e40af;
      --danger: #dc2626;
      --danger-bg: #fef2f2;
      --warn: #b45309;
      --warn-bg: #fffbeb;
      --ok: #15803d;
      --ok-bg: #f0fdf4;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 20px;
    }
    .wrap { max-width: 1040px; margin: 0 auto; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px 20px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }
    .hidden { display: none !important; }
    .auth-box { max-width: 420px; margin: 56px auto; }
    h1 { margin: 0 0 6px; font-size: 22px; }
    p.muted { margin: 0 0 14px; color: var(--muted); font-size: 14px; }
    label { display: block; font-size: 13px; font-weight: 600; margin: 10px 0 5px; }
    input, select {
      width: 100%;
      padding: 10px 12px;
      border: 1px solid var(--border);
      border-radius: 10px;
      font-size: 14px;
      background: #fff;
    }
    button {
      border: 0;
      border-radius: 10px;
      padding: 9px 14px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn-primary { background: var(--primary); color: #fff; width: 100%; margin-top: 14px; padding: 11px; }
    .btn-primary:hover { background: var(--primary-hover); }
    .btn-ghost { background: #eef2ff; color: var(--primary); }
    .btn-warn { background: var(--warn-bg); color: var(--warn); border: 1px solid #fde68a; }
    .btn-ok { background: var(--ok-bg); color: var(--ok); border: 1px solid #bbf7d0; }
    .btn-danger { background: var(--danger-bg); color: var(--danger); border: 1px solid #fecaca; }
    .btn-danger-solid { background: var(--danger); color: #fff; }
    .err { color: var(--danger); font-size: 13px; margin-top: 10px; min-height: 18px; }

    .topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      margin-bottom: 16px;
    }
    .switch-row {
      display: flex;
      align-items: center;
      gap: 10px;
      background: #f8fafc;
      border: 1px solid var(--border);
      padding: 8px 12px;
      border-radius: 12px;
      font-size: 13px;
      font-weight: 600;
    }
    .switch {
      position: relative;
      display: inline-block;
      width: 46px;
      height: 26px;
    }
    .switch input { opacity: 0; width: 0; height: 0; }
    .slider {
      position: absolute;
      inset: 0;
      background: #cbd5e1;
      border-radius: 999px;
      transition: .2s;
    }
    .slider:before {
      content: "";
      position: absolute;
      height: 20px;
      width: 20px;
      left: 3px;
      bottom: 3px;
      background: #fff;
      border-radius: 50%;
      transition: .2s;
    }
    .switch input:checked + .slider { background: var(--ok); }
    .switch input:checked + .slider:before { transform: translateX(20px); }

    .stats {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .stat-val { font-size: 26px; font-weight: 700; margin-top: 4px; }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
    }
    .toolbar-right { display: flex; gap: 8px; align-items: center; }
    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td {
      text-align: left;
      padding: 11px 10px;
      border-bottom: 1px solid var(--border);
      vertical-align: middle;
    }
    th { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
    .badge {
      display: inline-block;
      padding: 3px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
    }
    .badge-ok { background: var(--ok-bg); color: var(--ok); }
    .badge-frozen { background: var(--danger-bg); color: var(--danger); }
    .actions { display: flex; gap: 6px; flex-wrap: wrap; }

    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(15, 23, 42, 0.5);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      z-index: 50;
    }
    .modal-card { max-width: 440px; width: 100%; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div id="auth-card" class="card auth-box">
      <h1 id="auth-title">Superadmin</h1>
      <p id="auth-desc" class="muted">Memeriksa status akun superadmin...</p>
      <form id="auth-form">
        <label for="sa-username">Username</label>
        <input id="sa-username" required minlength="3" autocomplete="username" />
        <label for="sa-password">Password</label>
        <input id="sa-password" type="password" required minlength="6" autocomplete="current-password" />
        <button id="sa-submit" class="btn-primary" type="submit">Masuk</button>
        <div id="auth-err" class="err"></div>
      </form>
    </div>

    <div id="dash-card" class="hidden">
      <div class="card topbar">
        <div>
          <h1>Panel Superadmin</h1>
          <p class="muted" id="sa-sub">Kelola workspace, admin pendaftar, dan akses pendaftaran.</p>
        </div>
        <div class="actions">
          <div class="switch-row">
            <span>Pendaftaran Admin &amp; Workspace</span>
            <label class="switch">
              <input type="checkbox" id="reg-switch" />
              <span class="slider"></span>
            </label>
            <span id="reg-label">ON</span>
          </div>
          <button type="button" class="btn-ghost" id="btn-refresh">Refresh</button>
          <button type="button" class="btn-danger" id="btn-logout">Keluar</button>
        </div>
      </div>

      <div class="stats">
        <div class="card"><div class="muted">Total Workspace</div><div class="stat-val" id="c-ws">0</div></div>
        <div class="card"><div class="muted">Total Akun</div><div class="stat-val" id="c-users">0</div></div>
        <div class="card"><div class="muted">Total Alamat</div><div class="stat-val" id="c-addr">0</div></div>
        <div class="card"><div class="muted">Dibekukan</div><div class="stat-val" id="c-frozen">0</div></div>
      </div>

      <div class="card">
        <div class="toolbar">
          <strong>Daftar Workspace</strong>
          <div class="toolbar-right">
            <label for="sort-select" style="margin:0;">Urutkan:</label>
            <select id="sort-select" style="width:auto;">
              <option value="most">Pemakaian Terbanyak</option>
              <option value="least">Pemakaian Tersedikit</option>
              <option value="newest">Terbaru</option>
              <option value="oldest">Terlama</option>
            </select>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Workspace</th>
                <th>Admin</th>
                <th>Akun</th>
                <th>Alamat</th>
                <th>Status</th>
                <th>Dibuat</th>
                <th>Aksi</th>
              </tr>
            </thead>
            <tbody id="ws-tbody"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

  <div id="confirm-modal" class="modal-backdrop hidden">
    <div class="card modal-card">
      <h2 style="margin:0 0 8px;font-size:18px;">Konfirmasi Hapus Permanen</h2>
      <p class="muted" id="confirm-text">Yakin ingin menghapus workspace ini beserta seluruh data terkait?</p>
      <div class="modal-actions">
        <button type="button" class="btn-ghost" id="btn-cancel-del">Batal</button>
        <button type="button" class="btn-danger-solid" id="btn-confirm-del">Ya, Hapus Semua</button>
      </div>
    </div>
  </div>

  <script>
    const TOKEN_KEY = "sa_token";
    let token = localStorage.getItem(TOKEN_KEY) || "";
    let needsRegister = false;
    let pendingDelete = null;

    const $ = id => document.getElementById(id);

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
      if (!res.ok) {
        const err = new Error(data.error || "Gagal memproses permintaan.");
        err.status = res.status;
        throw err;
      }
      return data;
    }

    function fmtDate(iso) {
      if (!iso) return "-";
      try { return new Date(iso).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }); }
      catch { return iso; }
    }

    function esc(v) {
      return String(v ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;" }[c]));
    }

    async function checkStatus() {
      const st = await api("/api/superadmin/status");
      needsRegister = !st.initialized;
      setRegUI(Boolean(st.allow_public_register));
      if (!token) {
        showAuth();
        return;
      }
      try {
        await loadOverview();
        showDash();
      } catch {
        token = "";
        localStorage.removeItem(TOKEN_KEY);
        showAuth();
      }
    }

    function showAuth() {
      $("dash-card").classList.add("hidden");
      $("auth-card").classList.remove("hidden");
      $("auth-title").textContent = needsRegister ? "Daftar Superadmin (1x)" : "Login Superadmin";
      $("auth-desc").textContent = needsRegister
        ? "Belum ada akun superadmin. Setelah dibuat, pendaftaran superadmin akan terkunci permanen."
        : "Masuk khusus pemilik aplikasi.";
      $("sa-submit").textContent = needsRegister ? "Buat Akun Superadmin" : "Masuk";
    }

    function showDash() {
      $("auth-card").classList.add("hidden");
      $("dash-card").classList.remove("hidden");
    }

    function setRegUI(enabled) {
      $("reg-switch").checked = enabled;
      $("reg-label").textContent = enabled ? "ON" : "OFF";
    }

    async function loadOverview() {
      const sort = $("sort-select").value || "most";
      const data = await api("/api/superadmin/overview?sort=" + encodeURIComponent(sort));
      setRegUI(Boolean(data.allow_public_register));
      $("c-ws").textContent = data.counts.workspaces;
      $("c-users").textContent = data.counts.users;
      $("c-addr").textContent = data.counts.addresses;
      $("c-frozen").textContent = data.counts.frozen_workspaces;

      const rows = data.workspaces || [];
      $("ws-tbody").innerHTML = rows.length ? rows.map(w => {
        const frozen = !w.is_active;
        const admins = (w.admins || []).join(", ") || "-";
        return `<tr>
          <td><strong>${esc(w.name)}</strong><br><span class="muted" style="font-size:11px;">${esc(w.id)}</span></td>
          <td>${esc(admins)}</td>
          <td>${w.user_count}</td>
          <td>${w.address_count}</td>
          <td><span class="badge ${frozen ? "badge-frozen" : "badge-ok"}">${frozen ? "Beku" : "Aktif"}</span></td>
          <td>${esc(fmtDate(w.created_at))}</td>
          <td>
            <div class="actions">
              <button type="button" class="${frozen ? "btn-ok" : "btn-warn"}" onclick="toggleFreeze('${esc(w.id)}', ${frozen ? "false" : "true"})">
                ${frozen ? "Pulihkan" : "Bekukan"}
              </button>
              <button type="button" class="btn-danger" onclick="askDelete('${esc(w.id)}', '${esc(w.name)}')">Hapus</button>
            </div>
          </td>
        </tr>`;
      }).join("") : `<tr><td colspan="7" class="muted">Belum ada workspace.</td></tr>`;
    }

    async function toggleFreeze(wsId, freeze) {
      await api(`/api/superadmin/workspaces/${encodeURIComponent(wsId)}/${freeze ? "freeze" : "unfreeze"}`, { method: "POST" });
      await loadOverview();
    }

    function askDelete(wsId, name) {
      pendingDelete = wsId;
      $("confirm-text").textContent = `Hapus permanen workspace "${name}" (${wsId}) beserta seluruh akun, sesi, dan alamatnya?`;
      $("confirm-modal").classList.remove("hidden");
    }

    $("btn-cancel-del").addEventListener("click", () => {
      pendingDelete = null;
      $("confirm-modal").classList.add("hidden");
    });

    $("btn-confirm-del").addEventListener("click", async () => {
      if (!pendingDelete) return;
      await api(`/api/superadmin/workspaces/${encodeURIComponent(pendingDelete)}`, { method: "DELETE" });
      pendingDelete = null;
      $("confirm-modal").classList.add("hidden");
      await loadOverview();
    });

    $("auth-form").addEventListener("submit", async e => {
      e.preventDefault();
      $("auth-err").textContent = "";
      const username = $("sa-username").value.trim().toLowerCase();
      const password = $("sa-password").value;
      try {
        const path = needsRegister ? "/api/superadmin/register" : "/api/superadmin/login";
        const data = await api(path, { method: "POST", body: JSON.stringify({ username, password }) });
        token = data.token;
        localStorage.setItem(TOKEN_KEY, token);
        await loadOverview();
        showDash();
      } catch (err) {
        $("auth-err").textContent = err.message;
      }
    });

    $("reg-switch").addEventListener("change", async e => {
      const enabled = e.target.checked;
      try {
        const data = await api("/api/superadmin/settings/registration", {
          method: "POST",
          body: JSON.stringify({ allow_public_register: enabled })
        });
        setRegUI(Boolean(data.allow_public_register));
      } catch (err) {
        setRegUI(!enabled);
        alert(err.message);
      }
    });

    $("sort-select").addEventListener("change", loadOverview);
    $("btn-refresh").addEventListener("click", loadOverview);
    $("btn-logout").addEventListener("click", async () => {
      try { await api("/api/superadmin/logout", { method: "POST" }); } catch {}
      token = "";
      localStorage.removeItem(TOKEN_KEY);
      await checkStatus();
    });

    checkStatus().catch(err => {
      $("auth-desc").textContent = "Gagal memuat status: " + err.message;
    });
  </script>
</body>
</html>
"""


def _ensure_superadmin_indexes(db):
    db.superadmins.create_index([("username", ASCENDING)], unique=True)
    db.superadmin_sessions.create_index([("token", ASCENDING)], unique=True)
    db.app_settings.create_index([("key", ASCENDING)], unique=True)


def get_registration_setting(db) -> bool:
    _ensure_superadmin_indexes(db)
    doc = db.app_settings.find_one({"key": "registration"})
    if doc is None:
        env_val = os.environ.get("ALLOW_PUBLIC_REGISTER", "true").strip().lower()
        enabled = env_val not in {"0", "false", "no", "off"}
        db.app_settings.update_one(
            {"key": "registration"},
            {"$set": {"key": "registration", "allow_public_register": enabled, "updated_at": now_iso()}},
            upsert=True,
        )
        return enabled
    return bool(doc.get("allow_public_register", True))


def superadmin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header.replace("Bearer ", "", 1).strip() if header.startswith("Bearer ") else ""
        if not token:
            return jsonify({"error": "Token superadmin diperlukan."}), 401
        db = get_db()
        _ensure_superadmin_indexes(db)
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
    _ensure_superadmin_indexes(db)
    initialized = db.superadmins.count_documents({}) > 0
    return jsonify({
        "initialized": initialized,
        "allow_public_register": get_registration_setting(db),
    })


@app.post("/api/superadmin/register")
def superadmin_register():
    db = get_db()
    _ensure_superadmin_indexes(db)
    if db.superadmins.count_documents({}) > 0:
        return jsonify({"error": "Akun superadmin sudah terdaftar dan terkunci permanen."}), 403

    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip().lower()
    password = payload.get("password") or ""
    if len(username) < 3 or len(password) < 6:
        return jsonify({"error": "Username minimal 3 karakter dan password minimal 6 karakter."}), 400

    sa_id = "sa-" + uuid.uuid4().hex[:12]
    token = uuid.uuid4().hex
    ts = now_iso()
    db.superadmins.insert_one({
        "id": sa_id,
        "username": username,
        "password_hash": generate_password_hash(password),
        "created_at": ts,
    })
    db.superadmin_sessions.insert_one({
        "token": token,
        "superadmin_id": sa_id,
        "created_at": ts,
    })
    return jsonify({"token": token, "user": {"id": sa_id, "username": username}}), 201


@app.post("/api/superadmin/login")
def superadmin_login():
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip().lower()
    password = payload.get("password") or ""
    db = get_db()
    _ensure_superadmin_indexes(db)
    sa = db.superadmins.find_one({"username": username})
    if not sa or not check_password_hash(sa["password_hash"], password):
        return jsonify({"error": "Username atau password superadmin salah."}), 401
    token = uuid.uuid4().hex
    db.superadmin_sessions.insert_one({
        "token": token,
        "superadmin_id": sa["id"],
        "created_at": now_iso(),
    })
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
    _ensure_superadmin_indexes(db)
    db.app_settings.update_one(
        {"key": "registration"},
        {"$set": {"key": "registration", "allow_public_register": enabled, "updated_at": now_iso()}},
        upsert=True,
    )
    return jsonify({"allow_public_register": enabled})


@app.get("/api/superadmin/overview")
@superadmin_required
def superadmin_overview():
    sort_mode = (request.args.get("sort") or "most").strip().lower()
    db = get_db()
    workspaces = list(db.workspaces.find({}, {"_id": 0}))
    users = list(db.users.find({}, {"_id": 0, "id": 1, "workspace_id": 1, "username": 1, "role": 1, "is_active": 1}))
    addresses = list(db.addresses.find({}, {"_id": 0, "id": 1, "workspace_id": 1}))

    users_by_ws = {}
    for u in users:
        users_by_ws.setdefault(u["workspace_id"], []).append(u)

    addr_count_by_ws = {}
    for a in addresses:
        ws = a.get("workspace_id")
        addr_count_by_ws[ws] = addr_count_by_ws.get(ws, 0) + 1

    items = []
    frozen_count = 0
    for w in workspaces:
        ws_id = w["id"]
        is_active = w.get("is_active", 1)
        active_bool = is_active is not False and is_active != 0
        if not active_bool:
            frozen_count += 1
        ws_users = users_by_ws.get(ws_id, [])
        admins = [u["username"] for u in ws_users if u.get("role") == "admin"]
        u_cnt = len(ws_users)
        a_cnt = addr_count_by_ws.get(ws_id, 0)
        items.append({
            "id": ws_id,
            "name": w.get("name") or ws_id,
            "is_active": active_bool,
            "frozen_at": w.get("frozen_at"),
            "created_at": w.get("created_at") or "",
            "admins": admins,
            "user_count": u_cnt,
            "address_count": a_cnt,
            "usage_score": u_cnt + a_cnt,
        })

    if sort_mode == "least":
        items.sort(key=lambda x: (x["usage_score"], x["address_count"], x["created_at"]))
    elif sort_mode == "newest":
        items.sort(key=lambda x: x["created_at"], reverse=True)
    elif sort_mode == "oldest":
        items.sort(key=lambda x: x["created_at"])
    else:
        items.sort(key=lambda x: (x["usage_score"], x["address_count"], x["created_at"]), reverse=True)

    return jsonify({
        "allow_public_register": get_registration_setting(db),
        "counts": {
            "workspaces": len(items),
            "users": len(users),
            "addresses": len(addresses),
            "frozen_workspaces": frozen_count,
        },
        "workspaces": items,
    })


@app.post("/api/superadmin/workspaces/<ws_id>/freeze")
@superadmin_required
def superadmin_freeze_workspace(ws_id):
    db = get_db()
    ws = db.workspaces.find_one({"id": ws_id})
    if not ws:
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    ts = now_iso()
    db.workspaces.update_one({"id": ws_id}, {"$set": {"is_active": 0, "frozen_at": ts}})
    db.users.update_many({"workspace_id": ws_id}, {"$set": {"is_active": 0}})
    db.sessions.delete_many({"workspace_id": ws_id})
    return jsonify({"ok": True, "workspace_id": ws_id, "is_active": False})


@app.post("/api/superadmin/workspaces/<ws_id>/unfreeze")
@superadmin_required
def superadmin_unfreeze_workspace(ws_id):
    db = get_db()
    ws = db.workspaces.find_one({"id": ws_id})
    if not ws:
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    db.workspaces.update_one({"id": ws_id}, {"$set": {"is_active": 1, "frozen_at": None}})
    db.users.update_many({"workspace_id": ws_id}, {"$set": {"is_active": 1}})
    return jsonify({"ok": True, "workspace_id": ws_id, "is_active": True})


@app.delete("/api/superadmin/workspaces/<ws_id>")
@superadmin_required
def superadmin_delete_workspace(ws_id):
    db = get_db()
    ws = db.workspaces.find_one({"id": ws_id})
    if not ws:
        return jsonify({"error": "Workspace tidak ditemukan."}), 404
    db.user_hidden_addresses.delete_many({"workspace_id": ws_id})
    db.personal_details.delete_many({"workspace_id": ws_id})
    db.addresses.delete_many({"workspace_id": ws_id})
    db.sessions.delete_many({"workspace_id": ws_id})
    db.users.delete_many({"workspace_id": ws_id})
    db.workspaces.delete_one({"id": ws_id})
    return jsonify({"deleted": True, "workspace_id": ws_id})


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
