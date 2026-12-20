import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from functools import wraps

from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DA_DB_PATH", os.path.join(BASE_DIR, "daftar_alamat.db"))

app = Flask(__name__)
CORS(app)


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


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r[1] == column for r in rows)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            username TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'karyawan')),
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            UNIQUE(workspace_id, username),
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
        );

        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            role TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS addresses (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            phone_key TEXT NOT NULL,
            phone_original TEXT NOT NULL,
            nama TEXT NOT NULL,
            tag_daerah TEXT DEFAULT '',
            alamat_lengkap TEXT NOT NULL,
            link_maps TEXT DEFAULT '',
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT,
            UNIQUE(workspace_id, phone_key)
        );

        CREATE TABLE IF NOT EXISTS personal_details (
            key TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            address_id TEXT NOT NULL,
            alamat_pribadi TEXT DEFAULT '',
            catatan_pribadi TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_hidden_addresses (
            workspace_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            address_id TEXT NOT NULL,
            hidden_at TEXT NOT NULL,
            PRIMARY KEY (workspace_id, user_id, address_id)
        );
        """
    )

    if not _column_exists(conn, "users", "is_active"):
        conn.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")

    conn.commit()
    conn.close()


def auth_required(roles=None):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            token = header.replace("Bearer ", "", 1).strip() if header.startswith("Bearer ") else ""
            if not token:
                return jsonify({"error": "Token autentikasi diperlukan."}), 401

            row = get_db().execute(
                """
                SELECT s.token, s.user_id, s.workspace_id, s.role, u.username, u.is_active
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()

            if not row:
                return jsonify({"error": "Sesi tidak valid atau sudah berakhir."}), 401

            if not row["is_active"]:
                return jsonify({"error": "Akun Anda sedang dibekukan oleh Admin.", "code": "ACCOUNT_FROZEN"}), 403

            if roles and row["role"] not in roles:
                return jsonify({"error": "Akses ditolak untuk peran ini."}), 403

            g.auth = dict(row)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


@app.get("/api/health")
def health():
    return jsonify({"status": "ok", "mode": "offline-sqlite"})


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

    conn = get_db()
    exists = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
    if exists:
        return jsonify({"error": "Username sudah digunakan."}), 409

    ws_id = "ws-" + uuid.uuid4().hex[:12]
    user_id = str(uuid.uuid4())
    token = uuid.uuid4().hex
    ts = now_iso()

    conn.execute(
        "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
        (ws_id, workspace_name, ts),
    )
    conn.execute(
        """
        INSERT INTO users (id, workspace_id, username, password_hash, role, is_active, created_at)
        VALUES (?, ?, ?, ?, 'admin', 1, ?)
        """,
        (user_id, ws_id, username, generate_password_hash(password), ts),
    )
    conn.execute(
        "INSERT INTO sessions (token, user_id, workspace_id, role, created_at) VALUES (?, ?, ?, 'admin', ?)",
        (token, user_id, ws_id, ts),
    )
    conn.commit()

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

    user = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Username atau password salah."}), 401

    if not user["is_active"]:
        return jsonify({"error": "Akun Anda sedang dibekukan oleh Admin.", "code": "ACCOUNT_FROZEN"}), 403

    token = uuid.uuid4().hex
    conn = get_db()
    conn.execute(
        "INSERT INTO sessions (token, user_id, workspace_id, role, created_at) VALUES (?, ?, ?, ?, ?)",
        (token, user["id"], user["workspace_id"], user["role"], now_iso()),
    )
    conn.commit()

    return jsonify(
        {
            "token": token,
            "user": {
                "id": user["id"],
                "username": user["username"],
                "role": user["role"],
                "workspace_id": user["workspace_id"],
                "is_active": bool(user["is_active"]),
            },
        }
    )


@app.get("/api/users")
@auth_required(roles={"admin"})
def list_users():
    rows = get_db().execute(
        "SELECT id, username, role, is_active, workspace_id, created_at FROM users WHERE workspace_id = ? ORDER BY username",
        (g.auth["workspace_id"],),
    ).fetchall()
    return jsonify({"users": [dict(r) for r in rows]})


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

    conn = get_db()
    ws_id = g.auth["workspace_id"]
    if conn.execute("SELECT 1 FROM users WHERE workspace_id = ? AND username = ?", (ws_id, username)).fetchone():
        return jsonify({"error": "Username sudah ada di workspace ini."}), 409

    user_id = str(uuid.uuid4())
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO users (id, workspace_id, username, password_hash, role, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        """,
        (user_id, ws_id, username, generate_password_hash(password), role, ts),
    )
    conn.commit()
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
    conn = get_db()

    target = conn.execute(
        "SELECT id, username, role, is_active FROM users WHERE id = ? AND workspace_id = ?",
        (target_user_id, ws_id),
    ).fetchone()
    if not target:
        return jsonify({"error": "Akun tidak ditemukan di workspace ini."}), 404

    username = (payload.get("username") or target["username"]).strip().lower()
    role = (payload.get("role") or target["role"]).strip().lower()
    password = payload.get("password") or ""
    is_active = target["is_active"] if "is_active" not in payload else (1 if payload.get("is_active") else 0)

    if len(username) < 3:
        return jsonify({"error": "Username minimal 3 karakter."}), 400
    if role not in {"admin", "karyawan"}:
        return jsonify({"error": "Role harus admin atau karyawan."}), 400

    if target_user_id == g.auth["user_id"] and is_active == 0:
        return jsonify({"error": "Anda tidak dapat membekukan akun Anda sendiri."}), 400

    dup = conn.execute(
        "SELECT 1 FROM users WHERE workspace_id = ? AND username = ? AND id != ?",
        (ws_id, username, target_user_id),
    ).fetchone()
    if dup:
        return jsonify({"error": "Username sudah digunakan di workspace ini."}), 409

    if target["role"] == "admin" and (role != "admin" or is_active == 0):
        active_admin_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE workspace_id = ? AND role = 'admin' AND is_active = 1",
            (ws_id,),
        ).fetchone()["cnt"]
        if active_admin_count <= 1:
            return jsonify({"error": "Minimal harus ada 1 admin aktif di workspace."}), 400

    if password:
        if len(password) < 4:
            return jsonify({"error": "Password minimal 4 karakter."}), 400
        conn.execute(
            "UPDATE users SET username = ?, role = ?, is_active = ?, password_hash = ? WHERE id = ? AND workspace_id = ?",
            (username, role, is_active, generate_password_hash(password), target_user_id, ws_id),
        )
    else:
        conn.execute(
            "UPDATE users SET username = ?, role = ?, is_active = ? WHERE id = ? AND workspace_id = ?",
            (username, role, is_active, target_user_id, ws_id),
        )

    if is_active == 0:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (target_user_id,))
    else:
        conn.execute("UPDATE sessions SET role = ? WHERE user_id = ?", (role, target_user_id))

    conn.commit()

    updated = conn.execute(
        "SELECT id, username, role, is_active, workspace_id, created_at FROM users WHERE id = ?",
        (target_user_id,),
    ).fetchone()
    return jsonify({"user": dict(updated)})


@app.get("/api/addresses")
@auth_required()
def get_addresses():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    conn = get_db()

    addr_rows = conn.execute(
        """
        SELECT a.*
        FROM addresses a
        WHERE a.workspace_id = ?
          AND a.deleted_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM user_hidden_addresses h
              WHERE h.workspace_id = a.workspace_id
                AND h.user_id = ?
                AND h.address_id = a.id
          )
        ORDER BY a.nama COLLATE NOCASE
        """,
        (ws_id, user_id),
    ).fetchall()

    detail_rows = conn.execute(
        "SELECT * FROM personal_details WHERE workspace_id = ? AND user_id = ?",
        (ws_id, user_id),
    ).fetchall()

    hidden_rows = conn.execute(
        "SELECT address_id, hidden_at FROM user_hidden_addresses WHERE workspace_id = ? AND user_id = ?",
        (ws_id, user_id),
    ).fetchall()

    details_by_addr = {r["address_id"]: dict(r) for r in detail_rows}
    items = []
    for r in addr_rows:
        item = dict(r)
        item["personal_detail"] = details_by_addr.get(r["id"])
        items.append(item)

    return jsonify(
        {
            "addresses": items,
            "hidden_address_ids": [r["address_id"] for r in hidden_rows],
        }
    )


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

    conn = get_db()
    ts = now_iso()
    addr_id = (payload.get("id") or "").strip() or str(uuid.uuid4())

    existing = conn.execute(
        "SELECT * FROM addresses WHERE workspace_id = ? AND (id = ? OR phone_key = ?)",
        (ws_id, addr_id, phone_key),
    ).fetchone()

    if existing:
        addr_id = existing["id"]
        created_at = existing["created_at"]
        conn.execute(
            """
            UPDATE addresses
            SET phone_key = ?, phone_original = ?, nama = ?, tag_daerah = ?,
                alamat_lengkap = ?, link_maps = ?, updated_at = ?, deleted_at = NULL
            WHERE id = ? AND workspace_id = ?
            """,
            (phone_key, phone_orig, nama, tag, alamat, maps, ts, addr_id, ws_id),
        )
    else:
        created_at = ts
        conn.execute(
            """
            INSERT INTO addresses (
                id, workspace_id, phone_key, phone_original, nama, tag_daerah,
                alamat_lengkap, link_maps, created_by, created_at, updated_at, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (addr_id, ws_id, phone_key, phone_orig, nama, tag, alamat, maps, user_id, created_at, ts),
        )

    conn.execute(
        "DELETE FROM user_hidden_addresses WHERE workspace_id = ? AND user_id = ? AND address_id = ?",
        (ws_id, user_id, addr_id),
    )

    personal = payload.get("personal_detail")
    if isinstance(personal, dict):
        p_key = f"{ws_id}::{user_id}::{addr_id}"
        conn.execute(
            """
            INSERT INTO personal_details (key, workspace_id, user_id, address_id, alamat_pribadi, catatan_pribadi, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                alamat_pribadi = excluded.alamat_pribadi,
                catatan_pribadi = excluded.catatan_pribadi,
                updated_at = excluded.updated_at
            """,
            (
                p_key,
                ws_id,
                user_id,
                addr_id,
                (personal.get("alamat_pribadi") or "").strip(),
                (personal.get("catatan_pribadi") or "").strip(),
                ts,
            ),
        )

    conn.commit()
    row = conn.execute("SELECT * FROM addresses WHERE id = ?", (addr_id,)).fetchone()
    return jsonify({"address": dict(row)})


@app.delete("/api/addresses/<address_id>")
@auth_required()
def delete_address(address_id):
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    permanent = request.args.get("permanent") == "1"
    scope = (request.args.get("scope") or "personal").strip().lower()
    conn = get_db()

    if permanent:
        if g.auth["role"] != "admin":
            return jsonify({"error": "Hapus permanen hanya untuk Admin."}), 403
        conn.execute("DELETE FROM user_hidden_addresses WHERE workspace_id = ? AND address_id = ?", (ws_id, address_id))
        conn.execute("DELETE FROM personal_details WHERE workspace_id = ? AND address_id = ?", (ws_id, address_id))
        conn.execute("DELETE FROM addresses WHERE workspace_id = ? AND id = ?", (ws_id, address_id))
        conn.commit()
        return jsonify({"deleted": True, "permanent": True})

    if scope == "team":
        if g.auth["role"] != "admin":
            return jsonify({"error": "Blokir untuk tim hanya untuk Admin."}), 403
        conn.execute(
            "UPDATE addresses SET deleted_at = ?, updated_at = ? WHERE workspace_id = ? AND id = ?",
            (now_iso(), now_iso(), ws_id, address_id),
        )
        conn.commit()
        return jsonify({"deleted": True, "scope": "team"})

    conn.execute(
        """
        INSERT OR REPLACE INTO user_hidden_addresses (workspace_id, user_id, address_id, hidden_at)
        VALUES (?, ?, ?, ?)
        """,
        (ws_id, user_id, address_id, now_iso()),
    )
    conn.commit()
    return jsonify({"deleted": True, "scope": "personal"})


@app.get("/api/blocked")
@auth_required()
def list_blocked():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    is_admin = g.auth["role"] == "admin"
    conn = get_db()

    personal_rows = conn.execute(
        """
        SELECT a.*, h.hidden_at
        FROM user_hidden_addresses h
        JOIN addresses a ON a.id = h.address_id AND a.workspace_id = h.workspace_id
        WHERE h.workspace_id = ? AND h.user_id = ? AND a.deleted_at IS NULL
        ORDER BY h.hidden_at DESC
        """,
        (ws_id, user_id),
    ).fetchall()

    team_rows = []
    if is_admin:
        team_rows = conn.execute(
            """
            SELECT *
            FROM addresses
            WHERE workspace_id = ? AND deleted_at IS NOT NULL
            ORDER BY deleted_at DESC
            """,
            (ws_id,),
        ).fetchall()

    return jsonify(
        {
            "personal": [dict(r) for r in personal_rows],
            "team": [dict(r) for r in team_rows],
        }
    )


@app.post("/api/addresses/<address_id>/restore")
@auth_required()
def restore_address(address_id):
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    payload = request.get_json(silent=True) or {}
    scope = (request.args.get("scope") or payload.get("scope") or "personal").strip().lower()
    conn = get_db()

    if scope == "team":
        if g.auth["role"] != "admin":
            return jsonify({"error": "Pulihkan blokir tim hanya untuk Admin."}), 403
        conn.execute(
            "UPDATE addresses SET deleted_at = NULL, updated_at = ? WHERE workspace_id = ? AND id = ?",
            (now_iso(), ws_id, address_id),
        )
        conn.commit()
        return jsonify({"restored": True, "scope": "team"})

    conn.execute(
        "DELETE FROM user_hidden_addresses WHERE workspace_id = ? AND user_id = ? AND address_id = ?",
        (ws_id, user_id, address_id),
    )
    conn.commit()
    return jsonify({"restored": True, "scope": "personal"})


@app.get("/api/backup/export")
@auth_required()
def export_backup():
    ws_id = g.auth["workspace_id"]
    user_id = g.auth["user_id"]
    conn = get_db()

    addresses = [
        dict(r)
        for r in conn.execute("SELECT * FROM addresses WHERE workspace_id = ?", (ws_id,)).fetchall()
    ]
    personal_details = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM personal_details WHERE workspace_id = ? AND user_id = ?",
            (ws_id, user_id),
        ).fetchall()
    ]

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
    conn = get_db()

    existing_rows = conn.execute("SELECT * FROM addresses WHERE workspace_id = ?", (ws_id,)).fetchall()
    by_phone = {r["phone_key"]: dict(r) for r in existing_rows}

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
                conn.execute(
                    """
                    UPDATE addresses
                    SET nama = ?, tag_daerah = ?, alamat_lengkap = ?, link_maps = ?,
                        created_at = ?, updated_at = ?, deleted_at = NULL
                    WHERE id = ? AND workspace_id = ?
                    """,
                    (
                        (incoming.get("nama") or local_item["nama"]).strip(),
                        (incoming.get("tag_daerah") or local_item["tag_daerah"]).strip(),
                        (incoming.get("alamat_lengkap") or local_item["alamat_lengkap"]).strip(),
                        (incoming.get("link_maps") or local_item["link_maps"]).strip(),
                        inc_created,
                        now_iso(),
                        local_item["id"],
                        ws_id,
                    ),
                )
            skipped_existing += 1
            continue

        new_id = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO addresses (
                id, workspace_id, phone_key, phone_original, nama, tag_daerah,
                alamat_lengkap, link_maps, created_by, created_at, updated_at, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                new_id,
                ws_id,
                phone,
                (incoming.get("phone_original") or phone).strip(),
                (incoming.get("nama") or "Tanpa Nama").strip(),
                (incoming.get("tag_daerah") or "").strip(),
                (incoming.get("alamat_lengkap") or "").strip(),
                (incoming.get("link_maps") or "").strip(),
                user_id,
                inc_created,
                now_iso(),
            ),
        )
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
        exists = conn.execute("SELECT 1 FROM personal_details WHERE key = ?", (p_key,)).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO personal_details (key, workspace_id, user_id, address_id, alamat_pribadi, catatan_pribadi, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p_key,
                    ws_id,
                    user_id,
                    target_addr_id,
                    (detail.get("alamat_pribadi") or "").strip(),
                    (detail.get("catatan_pribadi") or "").strip(),
                    now_iso(),
                ),
            )

    conn.commit()
    return jsonify(
        {
            "added": added,
            "skipped_existing": skipped_existing,
            "skipped_invalid": skipped_invalid,
        }
    )


init_db()

if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
