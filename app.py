"""
Barangay Emergency Response & Assistance System (BERAS)
Starter project: Flask + SQLite

Run:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000

Default admin login (CHANGE THIS): admin / admin123
"""
import os
import secrets
import sqlite3
from datetime import datetime
from functools import wraps

from flask import (
    Flask, g, render_template, request, redirect, url_for,
    session, flash, jsonify, abort, send_from_directory,
)
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, os.environ.get("DATABASE_PATH", "beras.db"))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-change-me")
app.config["JSON_SORT_KEYS"] = False
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
CORS(app, resources={r"/api/*": {"origins": "*"}})

# ---- Configuration you can edit ------------------------------------------
BARANGAY_NAME = os.environ.get("BARANGAY_NAME", "Barangay Sample")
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
HOTLINES = [
    ("Emergency (National)", os.environ.get("HOTLINE_911", "911")),
    ("Barangay Hall", os.environ.get("HOTLINE_BARANGAY", "0000-000-0000")),
    ("BFP (Fire)", os.environ.get("HOTLINE_BFP", "0000-000-0000")),
    ("PNP (Police)", os.environ.get("HOTLINE_PNP", "0000-000-0000")),
    ("Rescue / Ambulance", os.environ.get("HOTLINE_AMBULANCE", "0000-000-0000")),
]
PRIORITIES = ["Low", "Medium", "High", "Critical"]


# ---- Database ------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


SCHEMA = """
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
"""


def init_db():
    db = sqlite3.connect(DATABASE)
    db.executescript(SCHEMA)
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
    db.commit()
    db.close()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_ref(prefix):
    return f"{prefix}-{datetime.now():%y%m%d}-{secrets.token_hex(2).upper()}"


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
    return dict(
        barangay_name=BARANGAY_NAME,
        current_user=session.get("username"),
        hotlines=HOTLINES,
    )


# ---- Public routes -------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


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
        if photo and photo.filename:
            extension = os.path.splitext(secure_filename(photo.filename))[1].lower()
            header = photo.stream.read(12)
            photo.stream.seek(0)
            valid_signatures = {
                ".jpg": header.startswith(b"\xff\xd8\xff"),
                ".jpeg": header.startswith(b"\xff\xd8\xff"),
                ".png": header.startswith(b"\x89PNG\r\n\x1a\n"),
                ".webp": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
            }
            if not valid_signatures.get(extension, False):
                flash("Attach a valid JPG, PNG, or WebP image (maximum 5 MB).", "danger")
                return render_template("report.html", puroks=PUROKS, types=INCIDENT_TYPES, form=f)
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            photo_filename = f"{secrets.token_hex(16)}{extension}"
            photo.save(os.path.join(UPLOAD_DIR, photo_filename))

        def to_float(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        ref = new_ref("INC")
        db = get_db()
        db.execute(
            """INSERT INTO incidents
               (ref_code, reporter_name, contact, incident_type, purok, address,
                latitude, longitude, description, image_filename, priority, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ref, name, contact, itype, f.get("purok"), f.get("address", "").strip(),
             to_float(f.get("latitude")), to_float(f.get("longitude")),
             f.get("description", "").strip(), photo_filename,
             "High" if itype in ("Fire", "Medical Emergency") else "Medium",
             "Reported", now(), now()),
        )
        db.commit()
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
        db.execute(
            """INSERT INTO assistance_requests
               (ref_code, resident_name, contact, purok, household_members,
                assistance_type, reason, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (ref, name, contact, f.get("purok"), members, atype,
             f.get("reason", "").strip(), "Pending", now(), now()),
        )
        db.commit()
        return redirect(url_for("submitted", ref=ref))
    return render_template("assistance.html", puroks=PUROKS, types=ASSISTANCE_TYPES, form={})


@app.route("/submitted/<ref>")
def submitted(ref):
    return render_template("submitted.html", ref=ref)


@app.route("/track", methods=["GET", "POST"])
def track():
    record, kind = None, None
    if request.method == "POST":
        ref = request.form.get("ref", "").strip().upper()
        db = get_db()
        record = db.execute("SELECT * FROM incidents WHERE ref_code = ?", (ref,)).fetchone()
        kind = "incident"
        if not record:
            record = db.execute(
                "SELECT * FROM assistance_requests WHERE ref_code = ?", (ref,)).fetchone()
            kind = "assistance"
        if not record:
            flash("No record found for that reference code.", "danger")
    return render_template("track.html", record=record, kind=kind)


# ---- Admin routes --------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = get_db().execute(
            "SELECT * FROM users WHERE username = ?",
            (request.form.get("username", "").strip(),),
        ).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            nxt = request.args.get("next")
            return redirect(nxt if nxt and nxt.startswith("/") else url_for("dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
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
    return render_template("dashboard.html", stats=stats, by_type=by_type, recent=recent)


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
        db.execute(
            """UPDATE incidents SET status=?, priority=?, assigned_to=?, admin_notes=?, updated_at=?
               WHERE id=?""",
            (status, priority, f.get("assigned_to", "").strip(),
             f.get("admin_notes", "").strip(), now(), incident_id),
        )
        db.commit()
        flash("Incident updated.", "success")
        return redirect(url_for("incident_detail", incident_id=incident_id))
    return render_template("incident_detail.html", r=row,
                           statuses=INCIDENT_STATUSES, priorities=PRIORITIES)


@app.route("/admin/incidents/<ref_code>/photo")
@login_required
def incident_photo(ref_code):
    row = get_db().execute(
        "SELECT image_filename FROM incidents WHERE ref_code = ?",
        (ref_code.upper(),),
    ).fetchone()
    if not row or not row["image_filename"]:
        abort(404)
    return send_from_directory(UPLOAD_DIR, row["image_filename"])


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
    db.execute(
        "UPDATE assistance_requests SET status=?, admin_notes=?, updated_at=? WHERE id=?",
        (status, request.form.get("admin_notes", "").strip(), now(), req_id),
    )
    db.commit()
    flash("Assistance request updated.", "success")
    return redirect(url_for("assistance_list"))


# ---- JSON API (for maps, mobile apps, future integrations) ---------------
@app.route("/api/health")
def api_health():
    return jsonify({"status": "ok", "service": "barangay-ers", "barangay": BARANGAY_NAME})


@app.route("/sw.js")
def service_worker():
    return send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")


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


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
