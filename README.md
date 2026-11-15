# Barangay Emergency Response & Assistance System (BERAS)

Starter web system built with **Python (Flask) + SQLite**. Open the folder in VS Code and improve from here.

## Features
- Residents: report an emergency (with optional GPS location), request assistance, track status by reference code
- Staff/admin: login, dashboard with stats, manage incidents (status, priority, assignee, notes), approve/deny assistance requests
- JSON API: `/api/incidents` (login required) for maps or mobile apps later

## Setup (VS Code)
1. Open this folder in VS Code (`File > Open Folder`).
2. Install the **Python** extension.
3. Open a terminal (`Ctrl+``) and run:

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

4. Visit http://127.0.0.1:5000
5. Staff login: `/login` with **admin / admin123** (change this immediately).

You can also press `F5` to run with the included debug configuration.

## Run it for the web and app access
This app is ready to be served on a public host and consumed by a browser or mobile app.

### Local web preview
```bash
python app.py
```

### Production-style deployment
```bash
gunicorn app:app --bind 0.0.0.0:$PORT
```

Set environment variables before running:
```bash
export SECRET_KEY="your-secret-key"
export BARANGAY_NAME="Barangay Sample"
export PORT=5000
export DATABASE_PATH="beras.db"
```

### Deploy to Render (free)
1. Push this folder to GitHub.
2. Log in to https://render.com
3. Click New + > Web Service
4. Connect your GitHub repo
5. Use these values:
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn app:app --bind 0.0.0.0:$PORT`
   - Add environment vars:
     - `SECRET_KEY` = a long random string
     - `BARANGAY_NAME` = Barangay Sample
     - `PORT` = 10000 (Render sets this automatically, but keep as needed)
     - `DATABASE_PATH` = beras.db
6. Deploy.

This repo already includes a `render.yaml` file for a quick Render setup.

### Mobile app / API access
The app exposes JSON endpoints for apps or future integrations:
- `GET /api/health`
- `GET /api/incidents` (staff login required)
- `GET /api/incidents/<ref_code>` (staff login required)
- `GET /api/assistance` (staff login required)

This makes it possible to open the app in a browser or connect a mobile app to the same backend.

## Project layout
```
app.py              routes, database, config (puroks, incident types, hotlines)
templates/          Jinja2 HTML pages
static/style.css    styling
beras.db            SQLite database (created on first run)
```

## Edit these first (top of app.py)
`BARANGAY_NAME`, `PUROKS`, `INCIDENT_TYPES`, `ASSISTANCE_TYPES`, `HOTLINES`.
Set a real secret key before deploying: `export SECRET_KEY="something-long-and-random"`.

## Ideas to build next
- Add/manage staff accounts and roles (admin vs. tanod)
- Live map of incidents (Leaflet.js using `/api/incidents`)
- SMS alerts via Semaphore / Twilio when a new incident arrives
- Resident registry and household records
- Evacuation center tracker and relief goods inventory
- Photo upload for incident reports
- Export reports to CSV/PDF
- CSRF protection (Flask-WTF), rate limiting, and HTTPS before going public
- Switch to Flask-SQLAlchemy + migrations as the data model grows
