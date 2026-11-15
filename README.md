# Barangay Emergency Response & Assistance System (BERAS)

Starter web system built with **Python (Flask) + SQLite / PostgreSQL**. Open the folder in VS Code and improve from here.

## Features
- Residents: report an emergency (with optional GPS location), request assistance, track status by reference code
- Staff/admin: login, dashboard with stats, manage incidents (status, priority, assignee, notes), approve/deny assistance requests
- Mobile-friendly layout with tap-to-call hotline and reporter links
- Installable PWA with cached public pages and on-device emergency report drafts
- Optional incident photo attachments (JPG, PNG, WebP; up to 5 MB)
- Staff incident search by reference, type, purok, reporter, contact, or description
- English / Filipino language switch and configurable barangay name, logo, and brand colors
- Resident-facing status history that records each status change
- Clear emergency guidance and privacy notices on public forms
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
5. Local staff login: `/login` with **admin / admin123**. This local fallback must not be used for a public deployment.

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
1. Push the project to GitHub.
2. Log in to https://render.com and select **New + > Blueprint**.
3. Connect the repository and select the `main` branch.
4. Review the settings from `render.yaml`, then create/apply the Blueprint.
5. When the service is live, open the URL Render provides.

The Blueprint generates `SECRET_KEY` and `ADMIN_PASSWORD` values. Find the generated `ADMIN_PASSWORD` in the Render service's Environment settings and use it to sign in as `admin`. Do not replace it with the local fallback.

Set `BARANGAY_NAME` to the official name, `DEFAULT_LANGUAGE` to `en` or `fil`, and `BRAND_LOGO` to a logo file stored under `static/`. The `BRAND_LOGO` setting updates the page logo and manifest; replace `static/icons/app-192.png` and `static/icons/app-512.png` too if you want the installed app icon to use your branding. Use `BRAND_PRIMARY`, `BRAND_SECONDARY`, and `BRAND_ACCENT` for the official brand colors (six-digit hex values). Update hotline environment variables with numbers verified by the barangay before launch. The app deliberately labels unset sample hotlines instead of making them callable.

### Phone and offline use
- Tap-to-call links use the phone's dialer; on a computer, the browser may ask which calling app to open. This does not place calls inside the website.
- Replace the placeholder hotline numbers in `app.py` or set the corresponding `HOTLINE_*` environment variables before sharing the app.
- The navigation language switch supports English and Filipino. Other local languages need reviewed translations before enabling them.
- On supported Android browsers, use **Install app** when it appears. On iPhone, open the site in Safari and use **Share > Add to Home Screen**.
- After the first online visit, the app can open its public pages offline. An emergency report's text is saved in browser storage on that device; the report is not sent until it is submitted while online. Photos are not saved as drafts.
- Drafts can contain personal details. Clear them on shared phones using **Clear saved draft**.
- The status timeline records the initial submission and later staff status changes. Older records created before the timeline feature may not have historical entries.

### Data retention warning
This starter app stores its SQLite database and uploaded photos on the service's local disk. Free hosting may discard that disk on restarts or redeploys. Do not rely on this setup for official emergency operations; use persistent database and file storage and test recovery before handling real reports.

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
static/sw.js        service worker for install/offline support
GET /manifest.webmanifest  dynamically branded PWA settings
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
- Export reports to CSV/PDF
- CSRF protection (Flask-WTF), rate limiting, and HTTPS before going public
- Switch to Flask-SQLAlchemy + migrations as the data model grows
