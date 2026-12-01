from functools import wraps
from PIL import Image, UnidentifiedImageError
from pathlib import Path
from uuid import uuid4
from flask import abort, current_app, jsonify, request
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename
from .extensions import db
from .models import AuditLog, Notification

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            if request.path.startswith("/api/"):
                return jsonify(error="Administrator access required", code="forbidden"), 403
            abort(403)
        return fn(*args, **kwargs)
    return wrapped

def payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, (jsonify(error="Expected a JSON object", code="invalid_json"), 400)
    return data, None

def audit(action, entity, entity_id=None, details=""):
    if current_user.is_authenticated:
        db.session.add(AuditLog(user_id=current_user.id, action=action, entity=entity,
            entity_id=entity_id, details=details[:700], ip_address=request.remote_addr))

def notify(user_id, title, message, category="system"):
    db.session.add(Notification(user_id=user_id, title=title[:140], message=message[:500], category=category))

def save_avatar(file):
    if not file or not file.filename:
        return None, "Select an image file"
    name = secure_filename(file.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return None, "Allowed image formats: PNG, JPG, JPEG or WEBP"
    if file.mimetype not in {"image/png", "image/jpeg", "image/webp"}:
        return None, "The uploaded file must be a valid image"
    target = Path(current_app.config["UPLOAD_FOLDER"])
    target.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}.{ext}"
    destination = target / filename
    file.save(destination)
    try:
        with Image.open(destination) as image:
            image.verify()
        with Image.open(destination) as image:
            if image.width > 4096 or image.height > 4096:
                destination.unlink(missing_ok=True)
                return None, "Image dimensions must be 4096 × 4096 pixels or smaller"
    except (UnidentifiedImageError, OSError):
        destination.unlink(missing_ok=True)
        return None, "The uploaded file is not a valid image"
    return f"uploads/{filename}", None
