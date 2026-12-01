from io import BytesIO
from flask import Blueprint, abort, current_app, jsonify, render_template, send_file, send_from_directory, request
from flask_login import current_user, login_required
from sqlalchemy import text
from werkzeug.utils import secure_filename
from .extensions import db
from .models import Employee

pages_bp = Blueprint("pages", __name__)

@pages_bp.get("/health")
def health():
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok", database="connected")
    except Exception:
        return jsonify(status="error", database="unavailable"), 503

@pages_bp.get("/")
@login_required
def dashboard():
    return render_template("workspace.html", section="dashboard", title="Overview")

@pages_bp.get("/team")
@login_required
def team():
    return render_template("workspace.html", section="team", title="People")

@pages_bp.get("/calendar")
@login_required
def calendar():
    return render_template("workspace.html", section="calendar", title="Availability calendar")

@pages_bp.get("/finder")
@login_required
def finder():
    return render_template("workspace.html", section="finder", title="Team finder")

@pages_bp.get("/workload")
@login_required
def workload():
    return render_template("workspace.html", section="workload", title="Workload")

@pages_bp.get("/leave")
@login_required
def leave():
    return render_template("workspace.html", section="leave", title="Leave")

@pages_bp.get("/analytics")
@login_required
def analytics():
    return render_template("workspace.html", section="analytics", title="Analytics")

@pages_bp.get("/admin")
@login_required
def admin():
    if not current_user.is_admin:
        abort(403)
    return render_template("workspace.html", section="admin", title="Administration")

@pages_bp.get("/profile")
@login_required
def profile():
    return render_template("workspace.html", section="profile", title="My profile")

@pages_bp.get("/share/<token>")
def shared_profile(token):
    employee = Employee.query.filter_by(share_token=token, active=True).first_or_404()
    return render_template("shared_profile.html", employee=employee)

@pages_bp.get("/uploads/<path:filename>")
def uploaded_file(filename):
    safe_name = secure_filename(filename)
    if safe_name != filename or not safe_name:
        abort(404)
    return send_from_directory(current_app.config["UPLOAD_FOLDER"], safe_name, max_age=3600)

@pages_bp.get("/profile/<int:employee_id>/qr.png")
@login_required
def profile_qr(employee_id):
    import qrcode
    employee = db.session.get(Employee, employee_id)
    if not employee or (not current_user.is_admin and (not current_user.employee or current_user.employee.id != employee_id)):
        abort(404)
    url = current_app.config.get("PUBLIC_BASE_URL", "")
    if not url:
        url = request.url_root
    image = qrcode.make(f"{url.rstrip('/')}/share/{employee.share_token}")
    output = BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return send_file(output, mimetype="image/png", download_name="teamline-profile-qr.png")
