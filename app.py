from datetime import datetime, timezone
from functools import wraps
import re
import secrets

from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_connection, init_db

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})

# Inisialisasi database & tabel saat server pertama kali dijalankan
init_db()


@app.route("/api/health", methods=["GET"])
def health():
    """Endpoint ringan untuk memastikan Flask dan SQLite siap digunakan."""
    try:
        conn = get_connection()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        return jsonify({"status": "ok", "service": "daftar-alamat-api"}), 200
    except Exception:
        app.logger.exception("Pemeriksaan kesehatan database gagal")
        return jsonify({"status": "error", "error": "Database belum siap."}), 503


def normalize_tag(tag: str) -> str:
    """Merapikan format tag daerah agar selalu diawali '#'."""
    cleaned = (tag or "").strip()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith("#") else f"#{cleaned}"


def normalize_wa_number(phone: str) -> tuple[str, str]:
    """
    Mengubah nomor telepon Indonesia (mis. 08xxxxxxxxxx / +628...) menjadi format WA (628...).
    Mengembalikan tuple: (no_telepon_wa, wa_status).
    """
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return "", "invalid"

    if digits.startswith("0"):
        normalized = "62" + digits[1:]
    elif digits.startswith("62"):
        normalized = digits
    else:
        normalized = "62" + digits

    # Validasi panjang minimal nomor WA Indonesia (62 + 8-13 digit)
    if len(normalized) < 10 or len(normalized) > 15:
        return "", "invalid"

    return normalized, "normalized"


def normalize_and_save_wa(conn, address_id: int, workspace_id: int, raw_phone: str) -> tuple[str, str]:
    """
    Menjalankan normalisasi nomor WA *setelah* data alamat tersimpan di database,
    lalu memperbarui kolom no_telepon_wa dan wa_status.
    """
    wa_number, wa_status = normalize_wa_number(raw_phone)
    conn.execute(
        """
        UPDATE addresses
        SET no_telepon_wa = ?, wa_status = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND workspace_id = ?
        """,
        (wa_number or None, wa_status, address_id, workspace_id),
    )
    return wa_number, wa_status


def get_bearer_token() -> str:
    """Mengambil token Bearer dari header Authorization."""
    auth_header = request.headers.get("Authorization", "").strip()
    if not auth_header.lower().startswith("bearer "):
        return ""
    return auth_header[7:].strip()


def require_auth(roles=None):
    """Middleware autentikasi & otorisasi berbasis sesi DB + workspace_id."""
    allowed_roles = set(roles) if roles else None

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            token = get_bearer_token()
            if not token:
                return jsonify({"error": "Token sesi tidak ditemukan."}), 401

            conn = get_connection()
            row = conn.execute(
                """
                SELECT u.id, u.username, u.role, u.workspace_id, u.is_active, s.token
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()

            if not row:
                conn.close()
                return jsonify({"error": "Sesi tidak valid atau sudah dicabut."}), 401

            if int(row["is_active"]) != 1:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
                conn.commit()
                conn.close()
                return jsonify({"error": "Akun telah dinonaktifkan oleh Admin."}), 401

            workspace_id = row["workspace_id"] or row["id"]
            conn.close()

            if allowed_roles and row["role"] not in allowed_roles:
                return jsonify({"error": "Akses ditolak untuk role ini."}), 403

            g.current_user = {
                "id": row["id"],
                "username": row["username"],
                "role": row["role"],
                "workspace_id": workspace_id,
                "token": row["token"],
            }
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def revoke_user_sessions(conn, user_id: int) -> None:
    """Mencabut seluruh sesi aktif milik user tertentu."""
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def create_session_response(conn, user_id: int, username: str, role: str, workspace_id: int, message: str, status_code: int = 200):
    """Membuat token sesi baru dan mengembalikan payload standar login/register."""
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions (token, user_id) VALUES (?, ?)",
        (token, user_id),
    )
    conn.commit()
    return jsonify(
        {
            "message": message,
            "token": token,
            "user": {
                "id": user_id,
                "username": username,
                "role": role,
                "workspace_id": workspace_id,
            },
        }
    ), status_code


# --- 1. AUTENTIKASI (Daftar Admin Mandiri & Login) ---
@app.route("/api/auth/register-admin", methods=["POST"])
def register_admin():
    """Mendaftarkan akun Admin baru dengan workspace terpisah miliknya sendiri."""
    data = request.get_json() or {}
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()

    if not username or not password:
        return jsonify({"error": "Username dan password wajib diisi."}), 400

    conn = get_connection()
    cursor = conn.cursor()

    if cursor.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
        conn.close()
        return jsonify({"error": "Username sudah digunakan."}), 409

    hashed_pw = generate_password_hash(password)
    cursor.execute(
        """
        INSERT INTO users (username, password, role, workspace_id, created_by, is_active)
        VALUES (?, ?, 'admin', NULL, NULL, 1)
        """,
        (username, hashed_pw),
    )
    new_admin_id = cursor.lastrowid
    workspace_id = new_admin_id

    # Set workspace_id mengarah ke dirinya sendiri (workspace baru)
    cursor.execute(
        "UPDATE users SET workspace_id = ?, created_by = ? WHERE id = ?",
        (workspace_id, new_admin_id, new_admin_id),
    )

    conn.commit()
    response = create_session_response(
        conn,
        user_id=new_admin_id,
        username=username,
        role="admin",
        workspace_id=workspace_id,
        message="Akun Admin baru berhasil didaftarkan.",
        status_code=201,
    )
    conn.close()
    return response


@app.route("/api/auth/login", methods=["POST"])
def login():
    """Login untuk Admin maupun Karyawan (default alur masuk)."""
    data = request.get_json() or {}
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()

    if not username or not password:
        return jsonify({"error": "Username dan password wajib diisi."}), 400

    conn = get_connection()
    user = conn.execute(
        """
        SELECT id, username, password, role, workspace_id, is_active
        FROM users
        WHERE username = ?
        """,
        (username,),
    ).fetchone()

    if not user:
        conn.close()
        return jsonify({"error": "Username tidak terdaftar."}), 401

    if int(user["is_active"]) != 1:
        revoke_user_sessions(conn, user["id"])
        conn.commit()
        conn.close()
        return jsonify({"error": "Akun dinonaktifkan oleh Admin."}), 403

    if not check_password_hash(user["password"], password):
        conn.close()
        return jsonify({"error": "Password salah."}), 401

    workspace_id = user["workspace_id"] or user["id"]
    response = create_session_response(
        conn,
        user_id=user["id"],
        username=user["username"],
        role=user["role"],
        workspace_id=workspace_id,
        message="Login berhasil.",
        status_code=200,
    )
    conn.close()
    return response


@app.route("/api/auth", methods=["POST"])
def auth_compat():
    """
    Endpoint kompatibilitas:
    - Jika database masih kosong -> daftar Admin pertama.
    - Jika sudah ada user -> login standar.
    """
    conn = get_connection()
    total_users = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"]
    conn.close()
    if total_users == 0:
        return register_admin()
    return login()


@app.route("/api/auth/me", methods=["GET"])
@require_auth()
def auth_me():
    """Mengembalikan profil user aktif untuk validasi sesi."""
    return jsonify({"user": g.current_user})


@app.route("/api/auth/logout", methods=["POST"])
@require_auth()
def auth_logout():
    """Logout manual dan menghapus token sesi aktif."""
    conn = get_connection()
    conn.execute("DELETE FROM sessions WHERE token = ?", (g.current_user["token"],))
    conn.commit()
    conn.close()
    return jsonify({"message": "Berhasil keluar."})


# --- 2. KELOLA USER / KARYAWAN & ADMIN TURUNAN (Per Workspace) ---
@app.route("/api/users", methods=["GET"])
@require_auth(roles=["admin"])
def list_users():
    """Menampilkan daftar akun dalam workspace Admin yang sedang login."""
    workspace_id = g.current_user["workspace_id"]
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT id, username, role, workspace_id, created_by, is_active, created_at
        FROM users
        WHERE workspace_id = ?
        ORDER BY CASE role WHEN 'admin' THEN 0 ELSE 1 END, username COLLATE NOCASE ASC
        """,
        (workspace_id,),
    ).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/users", methods=["POST"])
@require_auth(roles=["admin"])
def create_user():
    """
    Menambahkan karyawan atau admin turunan ke dalam workspace yang sama
    dengan Admin pembuatnya (sehingga berbagi karyawan & data alamat).
    """
    data = request.get_json() or {}
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()
    role = (data.get("role") or "karyawan").strip().lower()

    if not username or not password:
        return jsonify({"error": "Username dan password wajib diisi."}), 400
    if role not in ("admin", "karyawan"):
        return jsonify({"error": "Role harus 'admin' atau 'karyawan'."}), 400

    workspace_id = g.current_user["workspace_id"]
    creator_id = g.current_user["id"]

    conn = get_connection()
    if conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
        conn.close()
        return jsonify({"error": "Username sudah digunakan."}), 409

    hashed_pw = generate_password_hash(password)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO users (username, password, role, workspace_id, created_by, is_active)
        VALUES (?, ?, ?, ?, ?, 1)
        """,
        (username, hashed_pw, role, workspace_id, creator_id),
    )
    new_id = cursor.lastrowid
    conn.commit()
    conn.close()

    return jsonify({"message": "Akun berhasil ditambahkan ke tim.", "id": new_id}), 201


@app.route("/api/users/<int:user_id>", methods=["PUT"])
@require_auth(roles=["admin"])
def update_user(user_id):
    """Mengubah data akun dalam workspace yang sama."""
    workspace_id = g.current_user["workspace_id"]
    data = request.get_json() or {}
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()
    role = (data.get("role") or "").strip().lower()

    conn = get_connection()
    target = conn.execute(
        "SELECT id, username, role, is_active FROM users WHERE id = ? AND workspace_id = ?",
        (user_id, workspace_id),
    ).fetchone()
    if not target:
        conn.close()
        return jsonify({"error": "User tidak ditemukan di workspace ini."}), 404

    next_username = username or target["username"]
    next_role = role if role in ("admin", "karyawan") else target["role"]

    duplicate = conn.execute(
        "SELECT id FROM users WHERE username = ? AND id != ?",
        (next_username, user_id),
    ).fetchone()
    if duplicate:
        conn.close()
        return jsonify({"error": "Username sudah digunakan user lain."}), 409

    if password:
        hashed_pw = generate_password_hash(password)
        conn.execute(
            "UPDATE users SET username = ?, password = ?, role = ? WHERE id = ? AND workspace_id = ?",
            (next_username, hashed_pw, next_role, user_id, workspace_id),
        )
        revoke_user_sessions(conn, user_id)
    else:
        conn.execute(
            "UPDATE users SET username = ?, role = ? WHERE id = ? AND workspace_id = ?",
            (next_username, next_role, user_id, workspace_id),
        )

    conn.commit()
    conn.close()
    return jsonify({"message": "Data user berhasil diperbarui."})


@app.route("/api/users/<int:user_id>/status", methods=["PATCH"])
@require_auth(roles=["admin"])
def set_user_status(user_id):
    """Mengaktifkan/menonaktifkan akun dalam workspace yang sama & mencabut sesi bila nonaktif."""
    workspace_id = g.current_user["workspace_id"]
    data = request.get_json() or {}
    if "is_active" not in data:
        return jsonify({"error": "Field is_active wajib dikirim."}), 400

    is_active = 1 if bool(data["is_active"]) else 0
    if is_active == 0 and user_id == g.current_user["id"]:
        return jsonify({"error": "Tidak bisa menonaktifkan akun sendiri."}), 400

    conn = get_connection()
    target = conn.execute(
        "SELECT id, role FROM users WHERE id = ? AND workspace_id = ?",
        (user_id, workspace_id),
    ).fetchone()
    if not target:
        conn.close()
        return jsonify({"error": "User tidak ditemukan di workspace ini."}), 404

    if is_active == 0 and target["role"] == "admin":
        active_admins = conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM users
            WHERE workspace_id = ? AND role = 'admin' AND is_active = 1 AND id != ?
            """,
            (workspace_id, user_id),
        ).fetchone()["total"]
        if active_admins == 0:
            conn.close()
            return jsonify({"error": "Minimal harus ada 1 Admin aktif di workspace ini."}), 400

    conn.execute(
        "UPDATE users SET is_active = ? WHERE id = ? AND workspace_id = ?",
        (is_active, user_id, workspace_id),
    )
    if is_active == 0:
        revoke_user_sessions(conn, user_id)

    conn.commit()
    conn.close()

    status_label = "diaktifkan" if is_active == 1 else "dinonaktifkan dan sesinya dicabut"
    return jsonify({"message": f"Akun berhasil {status_label}.", "is_active": is_active})


# --- 3. API ALAMAT (Tampil Semua A-Z, Pencarian >= 3 Huruf, Normalisasi WA Pasca-Simpan) ---
@app.route("/api/addresses", methods=["GET"])
@require_auth(roles=["admin", "karyawan"])
def get_addresses():
    """Mengambil daftar alamat per workspace (default terurut A-Z untuk Home)."""
    workspace_id = g.current_user["workspace_id"]
    query = (request.args.get("q") or "").strip()

    conn = get_connection()
    if query:
        if len(query) < 3:
            conn.close()
            return jsonify([])

        like_query = f"%{query}%"
        rows = conn.execute(
            """
            SELECT * FROM addresses
            WHERE workspace_id = ?
              AND (nama LIKE ? OR tag_daerah LIKE ? OR alamat_lengkap LIKE ?)
            ORDER BY nama COLLATE NOCASE ASC
            """,
            (workspace_id, like_query, like_query, like_query),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM addresses
            WHERE workspace_id = ?
            ORDER BY nama COLLATE NOCASE ASC
            """,
            (workspace_id,),
        ).fetchall()

    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/addresses", methods=["POST"])
@require_auth(roles=["admin", "karyawan"])
def add_address():
    """Menyimpan alamat baru (nomor 08... disimpan dulu), lalu menormalisasi nomor WA."""
    workspace_id = g.current_user["workspace_id"]
    data = request.get_json() or {}

    nama = (data.get("nama") or "").strip()
    tag_daerah = normalize_tag(data.get("tag_daerah") or "")
    no_telepon = (data.get("no_telepon") or "").strip()
    alamat_lengkap = (data.get("alamat_lengkap") or "").strip()
    link_maps = (data.get("link_maps") or "").strip()

    if not nama or not no_telepon or not alamat_lengkap:
        return jsonify({"error": "Nama, Nomor Telepon, dan Alamat lengkap wajib diisi."}), 400

    conn = get_connection()
    cursor = conn.cursor()

    # 1. Simpan data awal (no_telepon asli tetap terjaga)
    cursor.execute(
        """
        INSERT INTO addresses (
            workspace_id, nama, tag_daerah, no_telepon, no_telepon_wa, wa_status, alamat_lengkap, link_maps
        )
        VALUES (?, ?, ?, ?, NULL, 'pending', ?, ?)
        """,
        (workspace_id, nama, tag_daerah, no_telepon, alamat_lengkap, link_maps),
    )
    new_id = cursor.lastrowid
    conn.commit()

    # 2. Normalisasi nomor WA setelah tersimpan
    wa_number, wa_status = normalize_and_save_wa(conn, new_id, workspace_id, no_telepon)
    conn.commit()
    conn.close()

    return jsonify(
        {
            "message": "Alamat berhasil ditambahkan.",
            "id": new_id,
            "no_telepon": no_telepon,
            "no_telepon_wa": wa_number,
            "wa_status": wa_status,
        }
    ), 201


@app.route("/api/addresses/<int:address_id>", methods=["PUT"])
@require_auth(roles=["admin", "karyawan"])
def update_address(address_id):
    """Memperbarui alamat dalam workspace yang sama & menormalisasi ulang WA setelah simpan."""
    workspace_id = g.current_user["workspace_id"]
    data = request.get_json() or {}

    nama = (data.get("nama") or "").strip()
    tag_daerah = normalize_tag(data.get("tag_daerah") or "")
    no_telepon = (data.get("no_telepon") or "").strip()
    alamat_lengkap = (data.get("alamat_lengkap") or "").strip()
    link_maps = (data.get("link_maps") or "").strip()

    if not nama or not no_telepon or not alamat_lengkap:
        return jsonify({"error": "Nama, Nomor Telepon, dan Alamat lengkap wajib diisi."}), 400

    conn = get_connection()
    existing = conn.execute(
        "SELECT id FROM addresses WHERE id = ? AND workspace_id = ?",
        (address_id, workspace_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "Alamat tidak ditemukan."}), 404

    # 1. Simpan perubahan utama dulu
    conn.execute(
        """
        UPDATE addresses
        SET nama = ?, tag_daerah = ?, no_telepon = ?, wa_status = 'pending',
            alamat_lengkap = ?, link_maps = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND workspace_id = ?
        """,
        (nama, tag_daerah, no_telepon, alamat_lengkap, link_maps, address_id, workspace_id),
    )
    conn.commit()

    # 2. Normalisasi nomor WA setelah simpan
    wa_number, wa_status = normalize_and_save_wa(conn, address_id, workspace_id, no_telepon)
    conn.commit()
    conn.close()

    return jsonify(
        {
            "message": "Alamat berhasil diperbarui.",
            "no_telepon": no_telepon,
            "no_telepon_wa": wa_number,
            "wa_status": wa_status,
        }
    )


@app.route("/api/addresses/<int:address_id>", methods=["DELETE"])
@require_auth(roles=["admin", "karyawan"])
def delete_address(address_id):
    """Menghapus alamat dalam workspace yang sama."""
    workspace_id = g.current_user["workspace_id"]
    conn = get_connection()
    cursor = conn.execute(
        "DELETE FROM addresses WHERE id = ? AND workspace_id = ?",
        (address_id, workspace_id),
    )
    conn.commit()
    conn.close()

    if cursor.rowcount == 0:
        return jsonify({"error": "Alamat tidak ditemukan."}), 404
    return jsonify({"message": "Alamat berhasil dihapus."})


# --- 4. BACKUP & RESTORE (Per Workspace, Mode Timpa) ---
@app.route("/api/backup", methods=["GET"])
@require_auth(roles=["admin", "karyawan"])
def export_backup():
    """Mengekspor data alamat milik workspace aktif ke format JSON."""
    workspace_id = g.current_user["workspace_id"]
    conn = get_connection()
    addresses = [
        dict(row)
        for row in conn.execute(
            """
            SELECT id, nama, tag_daerah, no_telepon, no_telepon_wa, wa_status, alamat_lengkap, link_maps
            FROM addresses
            WHERE workspace_id = ?
            ORDER BY nama COLLATE NOCASE ASC
            """,
            (workspace_id,),
        ).fetchall()
    ]
    conn.close()

    return jsonify(
        {
            "app": "daftar-alamat",
            "version": 2,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "exported_by": g.current_user["username"],
            "workspace_id": workspace_id,
            "addresses": addresses,
        }
    )


@app.route("/api/restore", methods=["POST"])
@require_auth(roles=["admin", "karyawan"])
def restore_backup():
    """Menimpa seluruh alamat pada workspace aktif & menormalisasi nomor WA setelah simpan."""
    workspace_id = g.current_user["workspace_id"]
    payload = request.get_json() or {}
    addresses = payload.get("addresses")

    if not isinstance(addresses, list):
        return jsonify({"error": "Format backup tidak valid: 'addresses' harus berupa list."}), 400

    cleaned_addresses = []
    for item in addresses:
        if not isinstance(item, dict):
            continue
        nama = (item.get("nama") or "").strip()
        no_telepon = (item.get("no_telepon") or "").strip()
        alamat_lengkap = (item.get("alamat_lengkap") or "").strip()
        if not nama or not no_telepon or not alamat_lengkap:
            continue
        cleaned_addresses.append(
            {
                "nama": nama,
                "tag_daerah": normalize_tag(item.get("tag_daerah") or ""),
                "no_telepon": no_telepon,
                "alamat_lengkap": alamat_lengkap,
                "link_maps": (item.get("link_maps") or "").strip(),
            }
        )

    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("DELETE FROM addresses WHERE workspace_id = ?", (workspace_id,))
        inserted_ids = []
        for item in cleaned_addresses:
            cursor.execute(
                """
                INSERT INTO addresses (
                    workspace_id, nama, tag_daerah, no_telepon, no_telepon_wa, wa_status, alamat_lengkap, link_maps
                )
                VALUES (?, ?, ?, ?, NULL, 'pending', ?, ?)
                """,
                (
                    workspace_id,
                    item["nama"],
                    item["tag_daerah"],
                    item["no_telepon"],
                    item["alamat_lengkap"],
                    item["link_maps"],
                ),
            )
            inserted_ids.append((cursor.lastrowid, item["no_telepon"]))
        conn.commit()

        # Normalisasi WA setelah simpan untuk semua data hasil restore
        for addr_id, raw_phone in inserted_ids:
            normalize_and_save_wa(conn, addr_id, workspace_id, raw_phone)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Gagal restore backup: {exc}"}), 500

    conn.close()
    return jsonify(
        {
            "message": "Restore berhasil (data workspace lama ditimpa).",
            "restored_count": len(cleaned_addresses),
        }
    )


if __name__ == "__main__":
    print("\nDaftar Alamat API aktif.")
    print("Tes koneksi di perangkat ini: http://127.0.0.1:5000/api/health")
    print("Untuk akses dari perangkat lain di Wi-Fi yang sama, gunakan IP Android:5000")
    print("Tekan CTRL+C untuk menghentikan server.\n")
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False,
        use_reloader=False,
        threaded=True,
    )
