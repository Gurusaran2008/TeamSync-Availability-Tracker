# Teamline — Team Availability Tracker

Teamline is an independent Flask + SQLite team operations workspace. It tracks employee availability as a database-backed Boolean, then layers team profiles, skill search, workload, leave, calendar scheduling, notifications, analytics and reporting around that core. It is a standalone replacement project; it does not modify the separately supplied AI Career Advisor repository.

## What works

- Live team directory with search, department/designation/availability/skill filters, sorting, pagination in the API, avatar/profile editing and employee CRUD.
- Secure password login and role-based admin/employee permissions. Passwords use Werkzeug's password hashing; administrators are created through an interactive CLI command. Public employee self-registration creates a new profile; an existing admin-provisioned profile cannot be claimed by registering its email.
- Boolean availability changes persist in SQLite through `PATCH /api/team/<id>/availability`. The UI updates optimistically, disables the switch during the request, restores its prior state on an error, and refreshes the server-confirmed result on success.
- Dashboard metrics and Chart.js charts, weekly/monthly/yearly trend summaries, department comparison, workload utilization, current-year availability heatmap and PDF report download.
- Daily/weekly/monthly calendar views with date navigation, future availability and team events, holidays, planned leave, recurring weekly/monthly entries (expanded into persisted future occurrences), leave requests, admin review and approved-leave availability synchronization.
- Skill-based team finder, workload task assignment/status tracking/capacity alerts, notification history/read state, team announcements, activity audit records, settings and department management.
- CSV import, CSV and Excel export, PDF reports and QR-linked public employee profiles.
- CSRF protection, role checks, server-side validation, JSON error responses, safe extension/MIME-checked avatar uploads, API documentation at `/api/docs`, database migrations, responsive layout, reduced-motion support and dark/light theme.

## Local setup

Requires Python 3.11+ and pip. From the project directory:

```bash
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                   # Windows: copy .env.example .env
```

Set `SECRET_KEY` in `.env` to a new random value (for example, `python -c "import secrets; print(secrets.token_urlsafe(48))"`). The default local database is `instance/team_availability.db`. Initialize the schema, create the first administrator, and start Flask:

```bash
flask --app app db upgrade
flask --app app create-admin
python app.py
```

Open `http://127.0.0.1:5000/`. Employees with no pre-provisioned profile can create an account at `/register`. To link a login to an employee profile created by an administrator, use `flask --app app create-employee-account` from a trusted operator console; it prompts for the email and an initial password. To run the backend/API suite use `pytest -q`.

## Database and migrations

The app reads `DATABASE_PATH` at runtime. Local SQLite defaults to the project's `instance/` directory. Commit Alembic migration files in `migrations/versions/`; apply them with `flask --app app db upgrade`. For a new schema change, edit `tracker/models.py`, run `flask --app app db migrate -m "describe change"`, inspect the generated migration, then run `flask --app app db upgrade`. Take a backup before applying migrations to a live database.

## Render deployment

The repository includes `render.yaml` for a Python web service with a persistent disk mounted at `/var/data`, a production-generated `SECRET_KEY`, SQLite at `/var/data/team_availability.db`, a health check at `/health`, and Gunicorn startup that applies migrations. Create the service from this repository in Render; confirm the disk is attached and set `PUBLIC_BASE_URL` to the service's HTTPS URL so QR profile links are correct. Render's filesystem outside the mounted persistent disk is ephemeral. Back up the SQLite file and `/var/data/uploads` separately; do not use SQLite without persistent disk for production data.

Alternative start command:

```bash
flask --app app db upgrade && gunicorn --workers 2 --threads 4 --timeout 120 --access-logfile - app:app
```

For Docker, build and run the included `Dockerfile`, mount a durable volume for `/var/data` (set `DATABASE_PATH=/var/data/team_availability.db` and `UPLOAD_FOLDER=/var/data/uploads`), and provide a strong `SECRET_KEY`.

## Core API

| Method and path | Purpose |
| --- | --- |
| `GET /api/team` | Search, filter, sort and paginate active team members (`q`, `department`, `designation`, `availability`, `skill`, `page`, `per_page`, `sort`). |
| `POST /api/team` | Admin adds an employee. |
| `GET /api/team/<id>` | Employee profile and availability history. |
| `PUT /api/team/<id>` | Admin or linked employee updates profile fields. |
| `PATCH /api/team/<id>/availability` | Admin or linked employee sets JSON `{"is_available": true}` or `false`. The value must be an actual JSON Boolean. |
| `DELETE /api/team/<id>` | Admin archives an employee while retaining linked history. |
| `GET /api/stats` | Team availability, capacity, leave and task statistics. |
| `GET /api/docs` | OpenAPI 3.0.3 JSON endpoint overview. |

Additional endpoints are namespaced under `/api`: `departments`, `calendar`, `leaves`, `tasks`, `notifications`, `announcements`, `analytics`, `heatmap`, `export`, `import`, `reports`, `audit`, `settings`, and `team/compare`. Mutating API requests require the session's `X-CSRFToken` header; the UI reads the token from the page meta tag. Private pages and APIs require login unless documented as public (`/health`, `/login`, `/register`, `/share/<token>`).

## Roles and data

The first administrator is created with `flask --app app create-admin`, which prompts for email and a password of at least 12 characters. Public registration always creates a fresh employee profile and cannot claim an existing profile or self-assign administrator privileges. Use `flask --app app create-employee-account` to securely link credentials to a provisioned employee profile from a trusted operator console. Admins manage team records, departments, settings, workload assignments, leave decisions, imports and announcements. Employees can manage their linked profile and availability, request leave and update their assigned task statuses. Calendar events and all business records persist in the configured database; profile images are stored in `UPLOAD_FOLDER`.

## Configuration

See `.env.example`. `SECRET_KEY` is required and must be unique/strong in production. `DATABASE_PATH` selects SQLite file location. `UPLOAD_FOLDER` selects avatar storage. `PUBLIC_BASE_URL` sets the origin encoded in QR links. `MAX_CONTENT_LENGTH` defaults to 5 MiB. The example Render service generates a secret and configures its disk path.

## Security notes

Use HTTPS in production, keep `.env` and database files private, and restrict administrator provisioning to trusted operators. Publicly shared profile links show a person's name, designation, department, skills, availability and contact email; share QR links accordingly. For organizations with strict privacy rules, disable or replace the public share endpoint before deployment. Back up both persistent SQLite data and uploaded images, and test restore procedures before upgrades.

## Known limitations

The analytics trend is an operational summary rather than a full event-sourced historical ledger: for days without a matching scheduled availability event, it uses the employee's current Boolean value. A future iteration should persist a dedicated availability-change history before relying on retrospective trend values for audit or workforce decisions. `/api/docs` currently provides a compact API overview, not a full interactive Swagger UI or exhaustive request/response schema catalog.
