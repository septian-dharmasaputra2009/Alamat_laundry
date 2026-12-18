import sqlite3
from pathlib import Path

# Lokasi database selalu dipatok ke folder backend agar konsisten
# terlepas dari direktori saat perintah "python app.py" dijalankan.
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "alamat.db"


def get_connection() -> sqlite3.Connection:
    """Membuka koneksi SQLite dengan konfigurasi aman untuk thread & lock."""
    conn = sqlite3.connect(
        str(DB_PATH),
        timeout=30,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db() -> None:
    """Menginisialisasi seluruh tabel dan index yang dibutuhkan aplikasi."""
    conn = get_connection()
    try:
        # Mode WAL membantu mengurangi benturan baca/tulis saat beberapa request masuk.
        conn.execute("PRAGMA journal_mode = WAL")

        # 1. Tabel pengguna (multi-admin & karyawan berbasis workspace_id)
        # - Admin yang daftar mandiri -> workspace_id mengarah ke dirinya sendiri (setelah INSERT).
        # - Admin turunan / karyawan yang dibuat admin -> mewarisi workspace_id pembuatnya.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'karyawan'
                    CHECK (role IN ('admin', 'karyawan')),
                workspace_id INTEGER,
                created_by INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active IN (0, 1)),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (workspace_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
            )
            """
        )

        # 2. Tabel sesi login (dicabut saat logout atau akun dinonaktifkan)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )

        # 3. Tabel daftar alamat per workspace
        # - no_telepon: menyimpan nomor asli yang diinput (mis. 08xxxxxxxxxx)
        # - no_telepon_wa: hasil normalisasi setelah simpan (mis. 628xxxxxxxxxx)
        # - wa_status: status proses normalisasi ('pending' | 'normalized' | 'invalid')
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS addresses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                nama TEXT NOT NULL,
                tag_daerah TEXT,
                no_telepon TEXT NOT NULL,
                no_telepon_wa TEXT,
                wa_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (wa_status IN ('pending', 'normalized', 'invalid')),
                alamat_lengkap TEXT NOT NULL,
                link_maps TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (workspace_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )

        # Index pendukung pencarian cepat & pengurutan A-Z per workspace
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_users_workspace
            ON users(workspace_id, role, username)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sessions_user
            ON sessions(user_id)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_addresses_workspace_nama
            ON addresses(workspace_id, nama COLLATE NOCASE)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_addresses_workspace_tag
            ON addresses(workspace_id, tag_daerah)
            """
        )

        conn.commit()
    finally:
        conn.close()
