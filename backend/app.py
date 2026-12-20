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


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
