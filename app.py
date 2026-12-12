"""
Barangay Emergency Response & Assistance System (BRGY-ERS)

Run:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000

Default admin login (CHANGE THIS): admin / admin123
"""
import base64
import csv
import io
import mimetypes
import os
import re
import secrets
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime
from functools import wraps
from urllib.parse import urlsplit

from flask import (
    Flask, g, render_template, request, redirect, url_for,
    session, flash, jsonify, abort, send_from_directory, Response,
)
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from translations import translate

try:
    import psycopg2
    import psycopg2.extras
    PSYCOPG2_AVAILABLE = True
except ImportError:
    psycopg2 = None
    PSYCOPG2_AVAILABLE = False

try:
    import cloudinary
    import cloudinary.uploader
    CLOUDINARY_AVAILABLE = True
except ImportError:
    cloudinary = None
    CLOUDINARY_AVAILABLE = False

CLOUDINARY_URL = os.environ.get("CLOUDINARY_URL")
if CLOUDINARY_URL and CLOUDINARY_AVAILABLE:
    try:
        cloudinary.config()
    except Exception as ce:
        print(f"[Cloudinary Config Warning]: {ce}")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_URL = os.environ.get("DATABASE_URL")
_default_db = "beras.db" if os.path.exists(os.path.join(BASE_DIR, "beras.db")) else "brgy_ers.db"
DATABASE = os.path.join(BASE_DIR, os.environ.get("DATABASE_PATH", _default_db))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))


def is_postgres():
    return bool(DATABASE_URL and PSYCOPG2_AVAILABLE)


app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-change-me")
app.config["JSON_SORT_KEYS"] = False
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024
CORS(app, resources={r"/api/*": {"origins": "*"}})

# ---- Configuration you can edit ------------------------------------------
BARANGAY_NAME = os.environ.get("BARANGAY_NAME", "Barangay Sample")
LANGUAGES = {"en": "English", "fil": "Filipino"}
DEFAULT_LANGUAGE = os.environ.get("DEFAULT_LANGUAGE", "en")
if DEFAULT_LANGUAGE not in LANGUAGES:
    DEFAULT_LANGUAGE = "en"


def configured_color(name, default):
    value = os.environ.get(name, default)
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else default


BRAND_PRIMARY = configured_color("BRAND_PRIMARY", "#10233f")
BRAND_SECONDARY = configured_color("BRAND_SECONDARY", "#2469a7")
BRAND_ACCENT = configured_color("BRAND_ACCENT", "#b83c34")
BRAND_LOGO = os.environ.get("BRAND_LOGO", "icons/app.svg").replace("\\", "/").lstrip("/")
if ".." in BRAND_LOGO.split("/") or not BRAND_LOGO.lower().endswith((".svg", ".png", ".jpg", ".jpeg")):
    BRAND_LOGO = "icons/app.svg"

PUROKS = os.environ.get("PUROKS", "Purok 1,Purok 2,Purok 3,Purok 4,Purok 5").split(",")
INCIDENT_TYPES = os.environ.get(
    "INCIDENT_TYPES",
    "Fire,Flood,Medical Emergency,Accident,Crime / Theft,Typhoon / Storm Damage,Earthquake,Other",
).split(",")
ASSISTANCE_TYPES = os.environ.get(
    "ASSISTANCE_TYPES",
    "Food Pack,Medical Assistance,Financial Assistance,Evacuation / Shelter,Transportation,Other",
).split(",")
INCIDENT_STATUSES = ["Reported", "Acknowledged", "Responding", "Resolved", "Closed"]
ASSISTANCE_STATUSES = ["Pending", "Approved", "Released", "Denied"]


def configured_hotline(name, default):
    value = os.environ.get(name, "").strip()
    if not value or value == "0000-000-0000":
        return default
    return value


HOTLINES = [
    ("Emergency (National)", os.environ.get("HOTLINE_911", "911")),
    ("Barangay Hall", configured_hotline("HOTLINE_BARANGAY", "0953-492-0006")),
    ("BFP (Fire)", configured_hotline("HOTLINE_BFP", "0930-214-6482")),
    ("PNP (Police)", configured_hotline("HOTLINE_PNP", "0970-976-2888")),
    ("Rescue / Ambulance", configured_hotline("HOTLINE_AMBULANCE", "0912-244-1474")),
]
PRIORITIES = ["Low", "Medium", "High", "Critical"]


# ---- Database ------------------------------------------------------------
class RowWrapper:
    def __init__(self, description, values):
        self._data = {}
        self._values = tuple(values)
        for i, col in enumerate(description):
            self._data[col[0]] = values[i]

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._data[key]

    def get(self, key, default=None):
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()

    def values(self):
        return self._data.values()

    def items(self):
        return self._data.items()

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._values)

    def __contains__(self, key):
        return key in self._data

    def __repr__(self):
        return repr(self._data)


class PostgresCursorWrapper:
    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid

    def _wrap_row(self, row):
        if row is None:
            return None
        if not self._cursor.description:
            return row
        return RowWrapper(self._cursor.description, row)

    def fetchone(self):
        row = self._cursor.fetchone()
        return self._wrap_row(row)

    def fetchall(self):
        rows = self._cursor.fetchall()
        if not rows:
            return []
        desc = self._cursor.description
        if not desc:
            return rows
        return [RowWrapper(desc, r) for r in rows]

    def __iter__(self):
        for r in self._cursor:
            yield self._wrap_row(r)


class PostgresConnectionWrapper:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        pg_sql = sql.replace("?", "%s")
        cursor = self._conn.cursor()
        stripped = pg_sql.strip().rstrip(";")
        lastrowid = None
        if stripped.upper().startswith("INSERT INTO") and "RETURNING" not in stripped.upper():
            try:
                cursor.execute("SAVEPOINT sp_insert;")
                cursor.execute(stripped + " RETURNING id;", params)
                res = cursor.fetchone()
                if res:
                    lastrowid = res[0]
                cursor.execute("RELEASE SAVEPOINT sp_insert;")
                return PostgresCursorWrapper(cursor, lastrowid=lastrowid)
            except Exception:
                cursor.execute("ROLLBACK TO SAVEPOINT sp_insert;")
        cursor.execute(pg_sql, params)
        return PostgresCursorWrapper(cursor, lastrowid=lastrowid)

    def executescript(self, script):
        old_autocommit = self._conn.autocommit
        try:
            self._conn.autocommit = True
            with self._conn.cursor() as cur:
                # Split and execute each statement individually for psycopg2 compatibility
                statements = [s.strip() for s in script.split(";") if s.strip()]
                for stmt in statements:
                    try:
                        cur.execute(stmt)
                    except Exception as e:
                        print(f"[Schema Warning] Statement skipped: {e} | SQL: {stmt[:80]}")
        finally:
            self._conn.autocommit = old_autocommit

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_db():
    if "db" not in g:
        if is_postgres():
            db_url = DATABASE_URL
            if db_url.startswith("postgres://"):
                db_url = db_url.replace("postgres://", "postgresql://", 1)
            try:
                raw_conn = psycopg2.connect(db_url)
                g.db = PostgresConnectionWrapper(raw_conn)
            except Exception as e:
                print(f"[DB Connection Error] {e}")
                raise RuntimeError(f"Database connection failed: {e}") from e
        else:
            conn = sqlite3.connect(DATABASE)
            conn.row_factory = sqlite3.Row
            g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.errorhandler(500)
def internal_error(error):
    import traceback
    tb = traceback.format_exc()
    print(f"[500 Internal Server Error]\n{tb}")
    db = g.pop("db", None)
    if db is not None:
        try:
            db.rollback()
        except Exception:
            pass
        try:
            db.close()
        except Exception:
            pass
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>500 - Server Error</title></head>
<body style="font-family:system-ui,sans-serif;padding:2rem;max-width:800px;margin:auto;background:#f8fafc;color:#1e293b;">
  <h1 style="color:#b83c34;margin-top:0;">500 · Internal Server Error</h1>
  <p>The server encountered an error processing your request. Error diagnostic details:</p>
  <pre style="background:#0f172a;color:#f8fafc;padding:1.25rem;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.4;">{tb or str(error)}</pre>
  <p style="margin-top:1.5rem;"><a href="/" style="display:inline-block;padding:.6rem 1.2rem;background:#10233f;color:#fff;text-decoration:none;border-radius:6px;font-weight:600;">&larr; Return to Home</a></p>
</body>
</html>""", 500


@app.errorhandler(Exception)
def unhandled_exception(e):
    import traceback
    tb = traceback.format_exc()
    print(f"[Unhandled Exception] {type(e).__name__}: {e}\n{tb}")
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"><title>Server Error</title></head>
<body style="font-family:system-ui,sans-serif;padding:2rem;max-width:800px;margin:auto;background:#f8fafc;color:#1e293b;">
  <h1 style="color:#b83c34;margin-top:0;">{type(e).__name__}</h1>
  <p>{e}</p>
  <pre style="background:#0f172a;color:#f8fafc;padding:1.25rem;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.4;">{tb}</pre>
  <p style="margin-top:1.5rem;"><a href="/" style="display:inline-block;padding:.6rem 1.2rem;background:#10233f;color:#fff;text-decoration:none;border-radius:6px;font-weight:600;">&larr; Return to Home</a></p>
</body>
</html>""", 500


SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT,
    role TEXT NOT NULL DEFAULT 'staff'
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_code TEXT UNIQUE NOT NULL,
    reporter_name TEXT NOT NULL,
    contact TEXT NOT NULL,
    incident_type TEXT NOT NULL,
    purok TEXT,
    address TEXT,
    latitude REAL,
    longitude REAL,
    description TEXT,
    image_filename TEXT,
    priority TEXT NOT NULL DEFAULT 'Medium',
    status TEXT NOT NULL DEFAULT 'Reported',
    assigned_to TEXT,
    admin_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assistance_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_code TEXT UNIQUE NOT NULL,
    resident_name TEXT NOT NULL,
    contact TEXT NOT NULL,
    purok TEXT,
    household_members INTEGER DEFAULT 1,
    assistance_type TEXT NOT NULL,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'Pending',
    admin_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_type TEXT NOT NULL,
    record_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    note TEXT,
    changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS advisories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'warning',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incident_photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_code TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    photo_data BLOB,
    cloudinary_url TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evacuation_centers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    location TEXT,
    capacity_families INTEGER NOT NULL DEFAULT 50,
    current_families INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN',
    notes TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_status_history_record
    ON status_history (record_type, record_id, id);
"""

SCHEMA_POSTGRES = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT,
    role TEXT NOT NULL DEFAULT 'staff'
);
CREATE TABLE IF NOT EXISTS incidents (
    id SERIAL PRIMARY KEY,
    ref_code TEXT UNIQUE NOT NULL,
    reporter_name TEXT NOT NULL,
    contact TEXT NOT NULL,
    incident_type TEXT NOT NULL,
    purok TEXT,
    address TEXT,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    description TEXT,
    image_filename TEXT,
    priority TEXT NOT NULL DEFAULT 'Medium',
    status TEXT NOT NULL DEFAULT 'Reported',
    assigned_to TEXT,
    admin_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assistance_requests (
    id SERIAL PRIMARY KEY,
    ref_code TEXT UNIQUE NOT NULL,
    resident_name TEXT NOT NULL,
    contact TEXT NOT NULL,
    purok TEXT,
    household_members INTEGER DEFAULT 1,
    assistance_type TEXT NOT NULL,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'Pending',
    admin_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS status_history (
    id SERIAL PRIMARY KEY,
    record_type TEXT NOT NULL,
    record_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    note TEXT,
    changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS advisories (
    id SERIAL PRIMARY KEY,
    message TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'warning',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incident_photos (
    id SERIAL PRIMARY KEY,
    ref_code TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    photo_data BYTEA,
    cloudinary_url TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evacuation_centers (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    location TEXT,
    capacity_families INTEGER NOT NULL DEFAULT 50,
    current_families INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN',
    notes TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_status_history_record
    ON status_history (record_type, record_id, id);
"""
SCHEMA = SCHEMA_SQLITE


# ---- SMS Notification Helper (Semaphore / Twilio) -------------------------
SMS_ENABLED = os.environ.get("SMS_ENABLED", "false").lower() in ("true", "1", "yes")
SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "semaphore").lower()
SEMAPHORE_API_KEY = os.environ.get("SEMAPHORE_API_KEY", "")
SEMAPHORE_SENDER_NAME = os.environ.get("SEMAPHORE_SENDER_NAME", "BRGY-ERS")
RESPONDER_NUMBERS = os.environ.get("RESPONDER_NUMBERS", "")


def sanitize_ph_phone(phone):
    """Sanitize Philippine phone numbers by stripping dashes, spaces, and formatting to 09XXXXXXXXX."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", str(phone))
    if digits.startswith("639") and len(digits) == 12:
        return "0" + digits[2:]
    if digits.startswith("9") and len(digits) == 10:
        return "0" + digits
    return digits


def send_sms(to_number, message):
    clean_to = sanitize_ph_phone(to_number)
    if not clean_to or not message:
        return False
    # Always print SMS dispatch log for tracking and local development
    print(f"[SMS Notification Log] TO: {clean_to} (raw: {to_number}) | MESSAGE: {message}")
    if not SMS_ENABLED:
        return True
    try:
        if SMS_PROVIDER == "semaphore" and SEMAPHORE_API_KEY:
            data = urllib.parse.urlencode({
                "apikey": SEMAPHORE_API_KEY,
                "number": clean_to,
                "message": message,
                "sendername": SEMAPHORE_SENDER_NAME
            }).encode("utf-8")
            req = urllib.request.Request("https://api.semaphore.co/api/v4/messages", data=data)
            with urllib.request.urlopen(req, timeout=8) as response:
                resp_body = response.read().decode("utf-8", errors="ignore")
                print(f"[Semaphore SMS Success] Sent to {clean_to}: {resp_body[:100]}")
                return response.status in (200, 201)
        elif SMS_PROVIDER == "twilio":
            account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
            auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
            from_number = os.environ.get("TWILIO_FROM_NUMBER")
            if account_sid and auth_token and from_number:
                intl_number = "+63" + clean_to[1:] if clean_to.startswith("0") else ("+" + clean_to)
                url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
                data = urllib.parse.urlencode({
                    "To": intl_number,
                    "From": from_number,
                    "Body": message
                }).encode("utf-8")
                req = urllib.request.Request(url, data=data)
                credentials = f"{account_sid}:{auth_token}".encode("ascii")
                req.add_header("Authorization", f"Basic {base64.b64encode(credentials).decode('ascii')}")
                with urllib.request.urlopen(req, timeout=8) as response:
                    return response.status in (200, 201)
    except Exception as e:
        print(f"[SMS Notification Error] Failed to send SMS to {clean_to}: {e}")
        return False
    return True


def alert_responders(message):
    """Broadcast an SMS alert to all configured barangay responder mobile numbers."""
    target_numbers = []
    bg_phone = os.environ.get("HOTLINE_BARANGAY")
    if bg_phone and bg_phone != "0000-000-0000":
        target_numbers.append(bg_phone)
    if RESPONDER_NUMBERS:
        for num in RESPONDER_NUMBERS.split(","):
            cleaned = num.strip()
            if cleaned and cleaned not in target_numbers:
                target_numbers.append(cleaned)
    for num in target_numbers:
        send_sms(num, message)


def init_db():
    seed_centers = [
        ("Barangay Multi-Purpose Gymnasium", "Barangay Complex", 120, 35, "OPEN", "Equipped with power generator, medical clinic, and relief storage.", now()),
        ("Central Elementary School Covered Court", "Purok 2", 80, 15, "OPEN", "Primary evacuation area for riverside puroks.", now()),
        ("Barangay Day Care & Youth Center", "Purok 4", 40, 0, "STANDBY", "Reserved standby facility for senior citizens and PWDs.", now()),
    ]
    if is_postgres():
        db_url = DATABASE_URL
        if db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql://", 1)
        try:
            raw_conn = psycopg2.connect(db_url)
        except Exception as e:
            print(f"[DB Init Error] Could not connect to PostgreSQL: {e}")
            return
        db = PostgresConnectionWrapper(raw_conn)
        # Run all DDL (including migrations) inside executescript so autocommit=True is used
        db.executescript(
            SCHEMA_POSTGRES + "\nALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'staff';"
        )
        row = db.execute("SELECT 1 FROM users WHERE username = ?", ("admin",)).fetchone()
        if not row:
            admin_password = os.environ.get("ADMIN_PASSWORD", "admin123")
            if not admin_password:
                raise RuntimeError("ADMIN_PASSWORD must not be empty.")
            db.execute(
                "INSERT INTO users (username, password_hash, full_name, role) VALUES (?,?,?,?)",
                ("admin", generate_password_hash(admin_password), "Barangay Administrator", "admin"),
            )
            db.commit()
        # Seed responder account
        resp_row = db.execute("SELECT 1 FROM users WHERE username = ?", ("responder",)).fetchone()
        if not resp_row:
            resp_password = os.environ.get("RESPONDER_PASSWORD", "responder123")
            db.execute(
                "INSERT INTO users (username, password_hash, full_name, role) VALUES (?,?,?,?)",
                ("responder", generate_password_hash(resp_password), "Barangay Tanod Responder", "responder"),
            )
            db.commit()
        # Seed evacuation centers
        evac_count = db.execute("SELECT COUNT(*) FROM evacuation_centers").fetchone()[0]
        if evac_count == 0:
            for c in seed_centers:
                db.execute(
                    "INSERT INTO evacuation_centers (name, location, capacity_families, current_families, status, notes, updated_at) VALUES (?,?,?,?,?,?,?)",
                    c,
                )
            db.commit()
        db.close()
    else:
        db = sqlite3.connect(DATABASE)
        db.executescript(SCHEMA_SQLITE)
        user_columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if "role" not in user_columns:
            db.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'staff'")
        columns = {row[1] for row in db.execute("PRAGMA table_info(incidents)")}
        if "image_filename" not in columns:
            db.execute("ALTER TABLE incidents ADD COLUMN image_filename TEXT")
        row = db.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone()
        if not row:
            admin_password = os.environ.get("ADMIN_PASSWORD", "admin123")
            if not admin_password:
                raise RuntimeError("ADMIN_PASSWORD must not be empty.")
            db.execute(
                "INSERT INTO users (username, password_hash, full_name, role) VALUES (?,?,?,?)",
                ("admin", generate_password_hash(admin_password), "Barangay Administrator", "admin"),
            )
        # Seed responder account
        resp_row = db.execute("SELECT 1 FROM users WHERE username = 'responder'").fetchone()
        if not resp_row:
            resp_password = os.environ.get("RESPONDER_PASSWORD", "responder123")
            db.execute(
                "INSERT INTO users (username, password_hash, full_name, role) VALUES (?,?,?,?)",
                ("responder", generate_password_hash(resp_password), "Barangay Tanod Responder", "responder"),
            )
        # Seed evacuation centers
        evac_count = db.execute("SELECT COUNT(*) FROM evacuation_centers").fetchone()[0]
        if evac_count == 0:
            for c in seed_centers:
                db.execute(
                    "INSERT INTO evacuation_centers (name, location, capacity_families, current_families, status, notes, updated_at) VALUES (?,?,?,?,?,?,?)",
                    c,
                )
        db.commit()
        db.close()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_ref(prefix):
    return f"{prefix}-{datetime.now():%y%m%d}-{secrets.token_hex(2).upper()}"


def get_active_advisory():
    try:
        db = get_db()
        return db.execute("SELECT * FROM advisories WHERE is_active = 1 ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None


# ---- Auth helpers --------------------------------------------------------
def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


@app.context_processor
def inject_globals():
    language = session.get("language", DEFAULT_LANGUAGE)
    return dict(
        barangay_name=BARANGAY_NAME,
        current_user=session.get("username"),
        current_role=session.get("role", "guest"),
        hotlines=HOTLINES,
        language=language,
        tr=lambda message: translate(message, language),
        brand_logo=BRAND_LOGO,
        brand_primary=BRAND_PRIMARY,
        brand_secondary=BRAND_SECONDARY,
        brand_accent=BRAND_ACCENT,
        active_advisory=get_active_advisory(),
    )


# ---- Public routes -------------------------------------------------------
@app.route("/language/<language>")
def set_language(language):
    if language not in LANGUAGES:
        abort(404)
    session["language"] = language
    next_url = request.args.get("next", "/")
    if (not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url):
        next_url = url_for("index")
    else:
        parsed = urlsplit(next_url)
        if parsed.scheme or parsed.netloc:
            next_url = url_for("index")
    return redirect(next_url)


@app.route("/")
def index():
    db = get_db()
    evac_centers = db.execute("SELECT * FROM evacuation_centers ORDER BY status DESC, id ASC").fetchall()
    return render_template("index.html", evac_centers=evac_centers)


@app.route("/report", methods=["GET", "POST"])
def report():
    if request.method == "POST":
        f = request.form
        name, contact = f.get("reporter_name", "").strip(), f.get("contact", "").strip()
        itype = f.get("incident_type", "")
        if not name or not contact or itype not in INCIDENT_TYPES:
            flash("Please fill in your name, contact number, and incident type.", "danger")
            return render_template("report.html", puroks=PUROKS, types=INCIDENT_TYPES, form=f)

        photo = request.files.get("photo")
        photo_filename = None
        photo_bytes = None
        photo_mime = None
        cloudinary_url = None
        if photo and photo.filename:
            header = photo.stream.read(16)
            photo.stream.seek(0)
            detected_ext = None
            detected_mime = None
            if header.startswith(b"\xff\xd8\xff"):
                detected_ext, detected_mime = ".jpg", "image/jpeg"
            elif header.startswith(b"\x89PNG\r\n\x1a\n"):
                detected_ext, detected_mime = ".png", "image/png"
            elif header.startswith(b"RIFF") and header[8:12] == b"WEBP":
                detected_ext, detected_mime = ".webp", "image/webp"

            if not detected_ext:
                flash("Attach a valid JPG, PNG, or WebP image (maximum 15 MB).", "danger")
                return render_template("report.html", puroks=PUROKS, types=INCIDENT_TYPES, form=f)
            photo_bytes = photo.read()
            photo_mime = detected_mime
            photo_filename = f"{secrets.token_hex(16)}{detected_ext}"

            if CLOUDINARY_URL and CLOUDINARY_AVAILABLE:
                try:
                    upload_res = cloudinary.uploader.upload(
                        photo_bytes,
                        folder="emergency/incidents",
                        public_id=f"{secrets.token_hex(8)}"
                    )
                    cloudinary_url = upload_res.get("secure_url")
                except Exception as ce:
                    print(f"[Cloudinary Upload Warning]: {ce}")

            try:
                os.makedirs(UPLOAD_DIR, exist_ok=True)
                with open(os.path.join(UPLOAD_DIR, photo_filename), "wb") as pf:
                    pf.write(photo_bytes)
            except Exception:
                pass

        def to_float(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        ref = new_ref("INC")
        db = get_db()
        submitted_at = now()
        incident_cursor = db.execute(
            """INSERT INTO incidents
               (ref_code, reporter_name, contact, incident_type, purok, address,
                latitude, longitude, description, image_filename, priority, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ref, name, contact, itype, f.get("purok"), f.get("address", "").strip(),
             to_float(f.get("latitude")), to_float(f.get("longitude")),
             f.get("description", "").strip(), photo_filename,
             "High" if itype in ("Fire", "Medical Emergency") else "Medium",
             "Reported", submitted_at, submitted_at),
        )
        if photo_bytes:
            try:
                db.execute(
                    """INSERT INTO incident_photos
                       (ref_code, filename, mime_type, photo_data, cloudinary_url, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (ref, photo_filename, photo_mime, photo_bytes, cloudinary_url, submitted_at),
                )
            except Exception as pe:
                print(f"[Database Photo Storage Warning]: {pe}")
        db.execute(
            """INSERT INTO status_history
               (record_type, record_id, status, note, changed_at)
               VALUES (?,?,?,?,?)""",
            ("incident", incident_cursor.lastrowid, "Reported", "Report submitted", submitted_at),
        )
        db.commit()
        # SMS notification to resident and barangay emergency responders
        send_sms(contact, f"BRGY-ERS: Report received. Ref Code: {ref}. Type: {itype}. Track your status at {request.host_url}track?ref={ref}")
        if itype in ("Fire", "Medical Emergency", "Flood", "Accident"):
            alert_responders(f"[BRGY-ERS ALERT] {itype} reported in {f.get('purok')}. Ref: {ref}. Reporter: {name} ({contact})")
        return redirect(url_for("submitted", ref=ref, draft="report"))
    return render_template("report.html", puroks=PUROKS, types=INCIDENT_TYPES, form={})


@app.route("/assistance", methods=["GET", "POST"])
def assistance():
    if request.method == "POST":
        f = request.form
        name, contact = f.get("resident_name", "").strip(), f.get("contact", "").strip()
        atype = f.get("assistance_type", "")
        if not name or not contact or atype not in ASSISTANCE_TYPES:
            flash("Please fill in your name, contact number, and assistance type.", "danger")
            return render_template("assistance.html", puroks=PUROKS, types=ASSISTANCE_TYPES, form=f)
        try:
            members = max(1, int(f.get("household_members", 1)))
        except ValueError:
            members = 1
        ref = new_ref("AST")
        db = get_db()
        submitted_at = now()
        assistance_cursor = db.execute(
            """INSERT INTO assistance_requests
               (ref_code, resident_name, contact, purok, household_members,
                assistance_type, reason, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (ref, name, contact, f.get("purok"), members, atype,
             f.get("reason", "").strip(), "Pending", submitted_at, submitted_at),
        )
        db.execute(
            """INSERT INTO status_history
               (record_type, record_id, status, note, changed_at)
               VALUES (?,?,?,?,?)""",
            ("assistance", assistance_cursor.lastrowid, "Pending", "Request submitted", submitted_at),
        )
        db.commit()
        send_sms(contact, f"BRGY-ERS: Assistance request received. Ref Code: {ref}. Type: {atype}. Track at {request.host_url}track?ref={ref}")
        return redirect(url_for("submitted", ref=ref))
    return render_template("assistance.html", puroks=PUROKS, types=ASSISTANCE_TYPES, form={})


@app.route("/submitted/<ref>")
def submitted(ref):
    db = get_db()
    req = db.execute("SELECT * FROM assistance_requests WHERE ref_code = ?", (ref.upper(),)).fetchone()
    inc = None
    if not req:
        inc = db.execute("SELECT * FROM incidents WHERE ref_code = ?", (ref.upper(),)).fetchone()
    return render_template("submitted.html", ref=ref, req=req, inc=inc)


@app.route("/track", methods=["GET", "POST"])
def track():
    record, kind, history = None, None, []
    ref = ""
    if request.method == "POST":
        ref = request.form.get("ref", "").strip().upper()
    elif request.method == "GET" and request.args.get("ref"):
        ref = request.args.get("ref", "").strip().upper()

    if ref:
        db = get_db()
        record = db.execute("SELECT * FROM incidents WHERE ref_code = ?", (ref,)).fetchone()
        kind = "incident"
        if not record:
            record = db.execute(
                "SELECT * FROM assistance_requests WHERE ref_code = ?", (ref,)).fetchone()
            kind = "assistance"
        if not record:
            flash("No record found for that reference code.", "danger")
        else:
            history = db.execute(
                """SELECT status, note, changed_at FROM status_history
                   WHERE record_type = ? AND record_id = ? ORDER BY id""",
                (kind, record["id"]),
            ).fetchall()
    return render_template("track.html", record=record, kind=kind, history=history, searched_ref=ref)


@app.route("/track/<ref_code>/update", methods=["POST"])
def track_followup(ref_code):
    ref_code = ref_code.strip().upper()
    note = request.form.get("followup_note", "").strip()
    if not note:
        flash("Please enter an update message.", "warning")
        return redirect(url_for("track", ref=ref_code))

    db = get_db()
    record = db.execute("SELECT * FROM incidents WHERE ref_code = ?", (ref_code,)).fetchone()
    kind = "incident"
    if not record:
        record = db.execute("SELECT * FROM assistance_requests WHERE ref_code = ?", (ref_code,)).fetchone()
        kind = "assistance"
    if not record:
        flash("No record found for that reference code.", "danger")
        return redirect(url_for("track"))

    t_now = now()
    db.execute(
        """INSERT INTO status_history
           (record_type, record_id, status, note, changed_at)
           VALUES (?, ?, ?, ?, ?)""",
        (kind, record["id"], "Resident Update", note, t_now),
    )
    table = "incidents" if kind == "incident" else "assistance_requests"
    db.execute(f"UPDATE {table} SET updated_at = ? WHERE id = ?", (t_now, record["id"]))
    db.commit()

    if kind == "incident" and record["priority"] in ("Critical", "High"):
        alert_responders(f"[BRGY-ERS ALERT] Update on {ref_code} ({record['incident_type']}): {note[:100]}")

    flash("Your follow-up update has been recorded for responders.", "success")
    return redirect(url_for("track", ref=ref_code))


# ---- Admin routes --------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = get_db().execute(
            "SELECT * FROM users WHERE username = ?",
            (request.form.get("username", "").strip(),),
        ).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            language = session.get("language", DEFAULT_LANGUAGE)
            role = user.get("role", "staff") if hasattr(user, "get") else (user["role"] if "role" in user else "staff")
            session.clear()
            session["language"] = language
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = role
            nxt = request.args.get("next")
            if nxt and nxt.startswith("/"):
                return redirect(nxt)
            if role == "responder":
                return redirect(url_for("responder_portal"))
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    language = session.get("language", DEFAULT_LANGUAGE)
    session.clear()
    session["language"] = language
    flash("You have been logged out.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
@login_required
def dashboard():
    db = get_db()
    stats = {
        "open_incidents": db.execute(
            "SELECT COUNT(*) FROM incidents WHERE status NOT IN ('Resolved','Closed')").fetchone()[0],
        "total_incidents": db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0],
        "pending_assist": db.execute(
            "SELECT COUNT(*) FROM assistance_requests WHERE status = 'Pending'").fetchone()[0],
        "total_assist": db.execute("SELECT COUNT(*) FROM assistance_requests").fetchone()[0],
    }
    by_type = db.execute(
        "SELECT incident_type, COUNT(*) AS n FROM incidents GROUP BY incident_type ORDER BY n DESC"
    ).fetchall()
    recent = db.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT 5").fetchall()
    map_incidents = []
    for r in db.execute(
        """SELECT id, ref_code, incident_type, purok, address, latitude, longitude,
                  priority, status, reporter_name, contact, created_at
           FROM incidents
           WHERE latitude IS NOT NULL AND longitude IS NOT NULL AND status NOT IN ('Resolved', 'Closed')
           ORDER BY id DESC LIMIT 60"""
    ).fetchall():
        item = dict(r)
        if item.get("latitude") is not None:
            try:
                item["latitude"] = float(item["latitude"])
            except (ValueError, TypeError):
                item["latitude"] = None
        if item.get("longitude") is not None:
            try:
                item["longitude"] = float(item["longitude"])
            except (ValueError, TypeError):
                item["longitude"] = None
        if item.get("created_at") and hasattr(item["created_at"], "strftime"):
            item["created_at"] = item["created_at"].strftime("%Y-%m-%d %H:%M:%S")
        elif item.get("created_at"):
            item["created_at"] = str(item["created_at"])
        map_incidents.append(item)
    advisories = db.execute("SELECT * FROM advisories ORDER BY id DESC LIMIT 5").fetchall()
    evac_centers = db.execute("SELECT * FROM evacuation_centers ORDER BY id ASC").fetchall()
    return render_template(
        "dashboard.html", stats=stats, by_type=by_type, recent=recent,
        map_incidents=map_incidents, advisories=advisories, evac_centers=evac_centers,
    )


@app.route("/admin/advisory", methods=["POST"])
@login_required
def admin_advisory():
    action = request.form.get("action")
    db = get_db()
    if action == "dismiss":
        db.execute("UPDATE advisories SET is_active = 0")
        db.commit()
        flash("Advisory cleared.", "info")
    else:
        message = request.form.get("message", "").strip()
        level = request.form.get("level", "warning")
        if message:
            db.execute("UPDATE advisories SET is_active = 0")
            db.execute(
                "INSERT INTO advisories (message, level, is_active, created_at) VALUES (?, ?, 1, ?)",
                (message, level, now())
            )
            db.commit()
            flash("Emergency advisory published.", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin/export/incidents.csv")
@login_required
def export_incidents_csv():
    db = get_db()
    rows = db.execute("SELECT * FROM incidents ORDER BY id DESC").fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Reference Code", "Date Filed", "Incident Type", "Purok", "Address",
        "Reporter Name", "Contact", "Priority", "Status", "Assigned To",
        "Latitude", "Longitude", "Admin Notes", "Last Updated"
    ])
    for r in rows:
        writer.writerow([
            r["id"], r["ref_code"], r["created_at"], r["incident_type"], r["purok"] or "",
            r["address"] or "", r["reporter_name"], r["contact"], r["priority"],
            r["status"], r["assigned_to"] or "", r["latitude"] or "", r["longitude"] or "",
            r["admin_notes"] or "", r["updated_at"]
        ])
    csv_data = "\ufeff" + output.getvalue()
    filename = f"incidents_{datetime.now():%Y%m%d_%H%M%S}.csv"
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.route("/admin/export/assistance.csv")
@login_required
def export_assistance_csv():
    db = get_db()
    rows = db.execute("SELECT * FROM assistance_requests ORDER BY id DESC").fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Reference Code", "Date Filed", "Resident Name", "Contact", "Purok",
        "Household Members", "Assistance Type", "Reason", "Status", "Admin Notes", "Last Updated"
    ])
    for r in rows:
        writer.writerow([
            r["id"], r["ref_code"], r["created_at"], r["resident_name"], r["contact"],
            r["purok"] or "", r["household_members"] or 1, r["assistance_type"],
            r["reason"] or "", r["status"], r["admin_notes"] or "", r["updated_at"]
        ])
    csv_data = "\ufeff" + output.getvalue()
    filename = f"assistance_{datetime.now():%Y%m%d_%H%M%S}.csv"
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.route("/admin/incidents")
@login_required
def incidents():
    status = request.args.get("status", "")
    query = request.args.get("q", "").strip()[:100]
    db = get_db()
    conditions, params = [], []
    if status in INCIDENT_STATUSES:
        conditions.append("status = ?")
        params.append(status)
    if query:
        conditions.append(
            "(ref_code LIKE ? OR incident_type LIKE ? OR purok LIKE ? "
            "OR reporter_name LIKE ? OR contact LIKE ? OR description LIKE ?)"
        )
        params.extend([f"%{query}%"] * 6)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = db.execute(
        f"SELECT * FROM incidents{where} ORDER BY id DESC", params
    ).fetchall()
    return render_template(
        "incidents.html", rows=rows, statuses=INCIDENT_STATUSES,
        current=status, query=query,
    )


@app.route("/admin/incidents/<int:incident_id>", methods=["GET", "POST"])
@login_required
def incident_detail(incident_id):
    db = get_db()
    row = db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if not row:
        abort(404)
    if request.method == "POST":
        f = request.form
        status = f.get("status") if f.get("status") in INCIDENT_STATUSES else row["status"]
        priority = f.get("priority") if f.get("priority") in PRIORITIES else row["priority"]
        changed_at = now()
        db.execute(
            """UPDATE incidents SET status=?, priority=?, assigned_to=?, admin_notes=?, updated_at=?
               WHERE id=?""",
            (status, priority, f.get("assigned_to", "").strip(),
             f.get("admin_notes", "").strip(), changed_at, incident_id),
        )
        if status != row["status"]:
            db.execute(
                """INSERT INTO status_history
                   (record_type, record_id, status, note, changed_at)
                   VALUES (?,?,?,?,?)""",
                ("incident", incident_id, status, "Status updated by barangay staff", changed_at),
            )
            send_sms(row["contact"], f"BRGY-ERS: Status for report {row['ref_code']} is now '{status}'. Track at {request.host_url}track?ref={row['ref_code']}")
        db.commit()
        flash("Incident updated.", "success")
        return redirect(url_for("incident_detail", incident_id=incident_id))
    return render_template("incident_detail.html", r=row,
                           statuses=INCIDENT_STATUSES, priorities=PRIORITIES)


@app.route("/admin/incidents/<ref_code>/photo")
@login_required
def incident_photo(ref_code):
    db = get_db()
    # 1. Check persistent incident_photos table in database
    try:
        photo_row = db.execute(
            "SELECT * FROM incident_photos WHERE ref_code = ?",
            (ref_code.upper(),),
        ).fetchone()
        if photo_row:
            photo_dict = dict(photo_row)
            if photo_dict.get("cloudinary_url"):
                return redirect(photo_dict["cloudinary_url"])
            if photo_dict.get("photo_data"):
                raw_bytes = bytes(photo_dict["photo_data"])
                mime = photo_dict.get("mime_type") or "image/jpeg"
                return Response(
                    raw_bytes,
                    mimetype=mime,
                    headers={"Cache-Control": "public, max-age=86400"},
                )
    except Exception as e:
        print(f"[Photo Lookup Warning]: {e}")

    # 2. Fallback to local disk file if present
    row = db.execute(
        "SELECT image_filename FROM incidents WHERE ref_code = ?",
        (ref_code.upper(),),
    ).fetchone()
    if row:
        row_dict = dict(row)
        if row_dict.get("image_filename"):
            file_path = os.path.join(UPLOAD_DIR, row_dict["image_filename"])
            if os.path.exists(file_path):
                return send_from_directory(UPLOAD_DIR, row_dict["image_filename"])

    abort(404)


@app.route("/admin/assistance")
@login_required
def assistance_list():
    rows = get_db().execute("SELECT * FROM assistance_requests ORDER BY id DESC").fetchall()
    return render_template("assistance_list.html", rows=rows, statuses=ASSISTANCE_STATUSES)


@app.route("/admin/assistance/<int:req_id>", methods=["POST"])
@login_required
def assistance_update(req_id):
    status = request.form.get("status")
    if status not in ASSISTANCE_STATUSES:
        abort(400)
    db = get_db()
    row = db.execute(
        "SELECT * FROM assistance_requests WHERE id = ?", (req_id,)
    ).fetchone()
    if not row:
        abort(404)
    changed_at = now()
    db.execute(
        "UPDATE assistance_requests SET status=?, admin_notes=?, updated_at=? WHERE id=?",
        (status, request.form.get("admin_notes", "").strip(), changed_at, req_id),
    )
    if status != row["status"]:
        db.execute(
            """INSERT INTO status_history
               (record_type, record_id, status, note, changed_at)
               VALUES (?,?,?,?,?)""",
            ("assistance", req_id, status, "Status updated by barangay staff", changed_at),
        )
        send_sms(row["contact"], f"BRGY-ERS: Aid request {row['ref_code']} is now '{status}'. Track at {request.host_url}track?ref={row['ref_code']}")
    db.commit()
    flash("Assistance request updated.", "success")
    return redirect(url_for("assistance_list"))


@app.route("/api/map/incidents")
@login_required
def api_map_incidents():
    db = get_db()
    rows = db.execute(
        """SELECT id, ref_code, incident_type, purok, address, latitude, longitude,
                  priority, status, reporter_name, contact, created_at
           FROM incidents
           WHERE latitude IS NOT NULL AND longitude IS NOT NULL
           ORDER BY id DESC LIMIT 100"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


# ---- JSON API (for maps, mobile apps, future integrations) ---------------
@app.route("/api/health")
def api_health():
    return jsonify({"status": "ok", "service": "barangay-ers", "barangay": BARANGAY_NAME})


@app.route("/sw.js")
def service_worker():
    return send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")


@app.route("/manifest.webmanifest")
def web_manifest():
    logo_type = mimetypes.guess_type(BRAND_LOGO)[0] or "image/svg+xml"
    icons = [
        {
            "src": url_for("static", filename="icons/app-192.png"),
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any maskable",
        },
        {
            "src": url_for("static", filename="icons/app-512.png"),
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any maskable",
        },
    ]
    if BRAND_LOGO:
        icons.insert(0, {
            "src": url_for("static", filename=BRAND_LOGO),
            "sizes": "any",
            "type": logo_type,
            "purpose": "any",
        })
    response = jsonify({
        "name": f"{BARANGAY_NAME} Emergency Response & Assistance",
        "short_name": "Barangay ERS",
        "description": "Report emergencies, request assistance, and contact emergency services.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f3f6fa",
        "theme_color": BRAND_PRIMARY,
        "icons": icons,
    })
    response.headers["Content-Type"] = "application/manifest+json"
    return response


@app.route("/api/incidents")
@login_required
def api_incidents():
    rows = get_db().execute(
        """SELECT ref_code, incident_type, purok, latitude, longitude, priority, status, created_at
           FROM incidents ORDER BY id DESC"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/incidents/<ref_code>")
@login_required
def api_incident_detail(ref_code):
    row = get_db().execute("SELECT * FROM incidents WHERE ref_code = ?", (ref_code.upper(),)).fetchone()
    if not row:
        return jsonify({"error": "Incident not found"}), 404
    return jsonify(dict(row))


@app.route("/api/assistance")
@login_required
def api_assistance():
    rows = get_db().execute(
        """SELECT ref_code, resident_name, purok, assistance_type, status, created_at
           FROM assistance_requests ORDER BY id DESC"""
    ).fetchall()
    return jsonify([dict(r) for r in rows])


# ---- Live Sync APIs for Instant Web <-> Mobile App Interaction -----------
@app.route("/api/dashboard/live")
@login_required
def api_dashboard_live():
    db = get_db()
    latest_id_row = db.execute("SELECT MAX(id) FROM incidents").fetchone()
    latest_id = latest_id_row[0] if latest_id_row and latest_id_row[0] else 0
    open_incidents = db.execute("SELECT COUNT(*) FROM incidents WHERE status NOT IN ('Resolved','Closed')").fetchone()[0]
    total_incidents = db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
    pending_assist = db.execute("SELECT COUNT(*) FROM assistance_requests WHERE status = 'Pending'").fetchone()[0]
    total_assist = db.execute("SELECT COUNT(*) FROM assistance_requests").fetchone()[0]
    
    recent = [
        dict(r) for r in db.execute(
            """SELECT id, ref_code, incident_type, priority, status, purok, reporter_name, contact, created_at 
               FROM incidents ORDER BY id DESC LIMIT 6"""
        ).fetchall()
    ]
    map_incidents = []
    for r in db.execute(
        """SELECT id, ref_code, incident_type, purok, address, latitude, longitude,
                  priority, status, reporter_name, contact, created_at
           FROM incidents
           WHERE latitude IS NOT NULL AND longitude IS NOT NULL AND status NOT IN ('Resolved', 'Closed')
           ORDER BY id DESC LIMIT 60"""
    ).fetchall():
        item = dict(r)
        for coord in ("latitude", "longitude"):
            if item.get(coord) is not None:
                try:
                    item[coord] = float(item[coord])
                except (ValueError, TypeError):
                    item[coord] = None
        if item.get("created_at") and hasattr(item["created_at"], "strftime"):
            item["created_at"] = item["created_at"].strftime("%Y-%m-%d %H:%M:%S")
        elif item.get("created_at"):
            item["created_at"] = str(item["created_at"])
        map_incidents.append(item)
    return jsonify({
        "latest_incident_id": latest_id,
        "open_incidents": open_incidents,
        "total_incidents": total_incidents,
        "pending_assist": pending_assist,
        "total_assist": total_assist,
        "recent": recent,
        "map_incidents": map_incidents,
        "server_time": now(),
    })


@app.route("/api/track/live/<ref_code>")
def api_track_live(ref_code):
    ref = ref_code.strip().upper()
    db = get_db()
    record = db.execute("SELECT * FROM incidents WHERE ref_code = ?", (ref,)).fetchone()
    kind = "incident"
    if not record:
        record = db.execute("SELECT * FROM assistance_requests WHERE ref_code = ?", (ref,)).fetchone()
        kind = "assistance"
    if not record:
        return jsonify({"found": False}), 404
        
    history = db.execute(
        """SELECT status, note, changed_at FROM status_history
           WHERE record_type = ? AND record_id = ? ORDER BY id ASC""",
        (kind, record["id"]),
    ).fetchall()
    
    rec = dict(record)
    return jsonify({
        "found": True,
        "kind": kind,
        "ref_code": rec["ref_code"],
        "status": rec["status"],
        "priority": rec.get("priority", "Medium") if kind == "incident" else None,
        "admin_notes": rec.get("admin_notes") or "",
        "assigned_to": rec.get("assigned_to") or "" if kind == "incident" else None,
        "updated_at": rec["updated_at"],
        "created_at": rec["created_at"],
        "history": [dict(h) for h in history]
    })


@app.route("/api/responder/live")
@login_required
def api_responder_live():
    db = get_db()
    open_incidents = [
        dict(r) for r in db.execute(
            """SELECT id, ref_code, incident_type, purok, address, latitude, longitude,
                      priority, status, reporter_name, contact, description, created_at
               FROM incidents 
               WHERE status NOT IN ('Resolved', 'Closed')
               ORDER BY CASE priority 
                   WHEN 'Critical' THEN 1 
                   WHEN 'High' THEN 2 
                   WHEN 'Medium' THEN 3 
                   ELSE 4 END, id DESC"""
        ).fetchall()
    ]
    latest_id_row = db.execute("SELECT MAX(id) FROM incidents").fetchone()
    latest_id = latest_id_row[0] if latest_id_row and latest_id_row[0] else 0
    return jsonify({
        "latest_incident_id": latest_id,
        "open_count": len(open_incidents),
        "incidents": open_incidents,
        "server_time": now(),
    })


# ---- Evacuation Centers Admin Routes --------------------------------------
@app.route("/admin/evacuation/<int:center_id>/adjust", methods=["POST"])
@login_required
def admin_evac_adjust(center_id):
    db = get_db()
    row = db.execute("SELECT * FROM evacuation_centers WHERE id = ?", (center_id,)).fetchone()
    if not row:
        abort(404)
    try:
        delta = int(request.form.get("delta", 0))
    except (ValueError, TypeError):
        delta = 0
    new_count = max(0, (row["current_families"] or 0) + delta)
    new_status = row["status"]
    if new_count >= row["capacity_families"]:
        new_status = "FULL"
    elif row["status"] == "FULL" and new_count < row["capacity_families"]:
        new_status = "OPEN"
    db.execute(
        "UPDATE evacuation_centers SET current_families = ?, status = ?, updated_at = ? WHERE id = ?",
        (new_count, new_status, now(), center_id)
    )
    db.commit()
    flash(f"Updated headcount for {row['name']} ({new_count}/{row['capacity_families']} families).", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin/evacuation/<int:center_id>/update", methods=["POST"])
@login_required
def admin_evac_update(center_id):
    db = get_db()
    row = db.execute("SELECT * FROM evacuation_centers WHERE id = ?", (center_id,)).fetchone()
    if not row:
        abort(404)
    f = request.form
    try:
        capacity = max(1, int(f.get("capacity_families", row["capacity_families"])))
        current = max(0, int(f.get("current_families", row["current_families"])))
    except (ValueError, TypeError):
        capacity, current = row["capacity_families"], row["current_families"]
    status = f.get("status", row["status"])
    notes = f.get("notes", "").strip()
    db.execute(
        "UPDATE evacuation_centers SET capacity_families = ?, current_families = ?, status = ?, notes = ?, updated_at = ? WHERE id = ?",
        (capacity, current, status, notes, now(), center_id)
    )
    db.commit()
    flash("Evacuation center updated.", "success")
    return redirect(url_for("dashboard"))


# ---- Relief Goods QR Scanner Routes --------------------------------------
@app.route("/admin/scan")
@login_required
def admin_scan():
    return render_template("scan.html")


@app.route("/api/assistance/lookup/<ref_code>")
@login_required
def api_assistance_lookup(ref_code):
    ref_code = ref_code.strip().upper()
    db = get_db()
    req = db.execute("SELECT * FROM assistance_requests WHERE ref_code = ?", (ref_code,)).fetchone()
    if not req:
        return jsonify({"found": False, "message": "Reference code not found."}), 404
    history = db.execute(
        "SELECT status, note, changed_at FROM status_history WHERE record_type = 'assistance' AND record_id = ? ORDER BY id DESC",
        (req["id"],)
    ).fetchall()
    return jsonify({
        "found": True,
        "record": dict(req),
        "history": [dict(h) for h in history]
    })


@app.route("/api/assistance/claim/<ref_code>", methods=["POST"])
@login_required
def api_assistance_claim(ref_code):
    ref_code = ref_code.strip().upper()
    db = get_db()
    req = db.execute("SELECT * FROM assistance_requests WHERE ref_code = ?", (ref_code,)).fetchone()
    if not req:
        return jsonify({"success": False, "message": "Record not found."}), 404
    if req["status"] == "Released":
        return jsonify({
            "success": False,
            "already_claimed": True,
            "message": f"Already claimed! Relief goods for {ref_code} were previously released.",
            "record": dict(req)
        })
    t_now = now()
    user_name = session.get("username", "Staff")
    note = f"Relief goods distributed & scanned by {user_name}"
    db.execute("UPDATE assistance_requests SET status = 'Released', updated_at = ? WHERE id = ?", (t_now, req["id"]))
    db.execute(
        "INSERT INTO status_history (record_type, record_id, status, note, changed_at) VALUES (?, ?, ?, ?, ?)",
        ("assistance", req["id"], "Released", note, t_now)
    )
    db.commit()
    send_sms(req["contact"], f"BRGY-ERS: Relief goods for {ref_code} ({req['assistance_type']}) have been claimed. Thank you!")
    return jsonify({
        "success": True,
        "message": f"Successfully distributed! Relief goods marked as Released for {req['resident_name']}.",
        "record": dict(req)
    })


# ---- Mobile Responder Portal Routes --------------------------------------
@app.route("/responder")
@login_required
def responder_portal():
    db = get_db()
    open_incidents = db.execute(
        """SELECT * FROM incidents 
           WHERE status NOT IN ('Resolved', 'Closed')
           ORDER BY CASE priority 
               WHEN 'Critical' THEN 1 
               WHEN 'High' THEN 2 
               WHEN 'Medium' THEN 3 
               ELSE 4 END, id DESC"""
    ).fetchall()
    recent_resolved = db.execute(
        "SELECT * FROM incidents WHERE status IN ('Resolved', 'Closed') ORDER BY updated_at DESC LIMIT 6"
    ).fetchall()
    return render_template(
        "responder.html",
        open_incidents=open_incidents,
        recent_resolved=recent_resolved,
    )


@app.route("/responder/incident/<int:incident_id>/status", methods=["POST"])
@login_required
def responder_update_status(incident_id):
    db = get_db()
    row = db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if not row:
        abort(404)
    new_status = request.form.get("status")
    if new_status not in INCIDENT_STATUSES:
        abort(400)
    note = request.form.get("responder_note", "").strip()
    user_name = session.get("username", "Responder")
    t_now = now()
    history_note = f"Responder ({user_name}): {note}" if note else f"Status updated to '{new_status}' by {user_name}"
    db.execute(
        "UPDATE incidents SET status = ?, assigned_to = COALESCE(assigned_to, ?), updated_at = ? WHERE id = ?",
        (new_status, user_name, t_now, incident_id)
    )
    db.execute(
        "INSERT INTO status_history (record_type, record_id, status, note, changed_at) VALUES (?, ?, ?, ?, ?)",
        ("incident", incident_id, new_status, history_note, t_now)
    )
    db.commit()
    send_sms(row["contact"], f"BRGY-ERS: Responders are now '{new_status}' for your report {row['ref_code']}.")
    flash(f"Incident {row['ref_code']} updated to '{new_status}'.", "success")
    return redirect(url_for("responder_portal"))


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
