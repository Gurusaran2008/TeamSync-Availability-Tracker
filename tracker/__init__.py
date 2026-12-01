import os
from pathlib import Path
from flask import Flask, jsonify, render_template, request
from flask_login import current_user
from .extensions import db, login_manager, csrf, migrate

@login_manager.user_loader
def load_user(user_id):
    from .models import User
    return db.session.get(User, int(user_id))

def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True, template_folder="../templates", static_folder="../static")
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    database_path = os.environ.get("DATABASE_PATH", str(Path(app.instance_path) / "team_availability.db"))
    if database_path.startswith("sqlite:///"):
        database_uri = database_path
    else:
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        database_uri = "sqlite:///" + str(Path(database_path).resolve())
    upload_dir = os.environ.get("UPLOAD_FOLDER", str(Path(app.static_folder) / "uploads"))
    if not Path(upload_dir).is_absolute():
        upload_dir = str((Path(app.root_path).parent / upload_dir).resolve())
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "local-only-change-this-secret"),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", ""),
        SQLALCHEMY_DATABASE_URI=database_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=int(os.environ.get("MAX_CONTENT_LENGTH", 5 * 1024 * 1024)),
        UPLOAD_FOLDER=upload_dir,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_HTTPONLY=True,
        WTF_CSRF_TIME_LIMIT=3600,
    )
    if test_config:
        app.config.update(test_config)
    if os.environ.get("FLASK_ENV") == "production" and app.config["SECRET_KEY"] == "local-only-change-this-secret":
        raise RuntimeError("Set SECRET_KEY to a strong random value before production startup.")
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production"
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Sign in to access the team workspace."
    login_manager.login_message_category = "info"
    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify(error="Authentication required", code="unauthorized"), 401
        from flask import redirect, url_for
        return redirect(url_for("auth.login", next=request.url))
    csrf.init_app(app)
    migrate.init_app(app, db)
    from . import models
    from .auth import auth_bp
    from .views import pages_bp
    from .api import api_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    @app.context_processor
    def inject_shell_data():
        count = 0
        if current_user.is_authenticated:
            from .models import Notification
            count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
        return {"unread_notification_count": count}

    @app.get("/api/docs")
    def api_docs():
        return jsonify({
            "openapi": "3.0.3", "info": {"title": "Team Availability Tracker API", "version": "1.0.0"},
            "paths": {"/api/team": {"get": {"summary": "List/search/filter team members"}, "post": {"summary": "Create an employee (administrator)"}},
                "/api/team/{id}": {"put": {"summary": "Update employee details"}, "delete": {"summary": "Delete employee (administrator)"}},
                "/api/team/{id}/availability": {"patch": {"summary": "Set Boolean availability"}},
                "/api/stats": {"get": {"summary": "Availability and workload metrics"}},
                "/api/calendar": {"get": {"summary": "Calendar events"}, "post": {"summary": "Schedule availability or event"}},
                "/api/leaves": {"get": {"summary": "List leave requests"}, "post": {"summary": "Submit leave request"}},
                "/api/tasks": {"get": {"summary": "List workload tasks"}, "post": {"summary": "Assign task"}},
                "/api/analytics": {"get": {"summary": "Weekly, monthly and yearly analytics"}},
                "/api/notifications": {"get": {"summary": "Notification history"}}}
        })

    @app.errorhandler(400)
    def bad_request(error):
        if request.path.startswith("/api/"):
            return jsonify(error=getattr(error, "description", "Bad request"), code="bad_request"), 400
        return render_template("error.html", code=400, message="The request could not be processed."), 400

    @app.errorhandler(403)
    def forbidden(error):
        if request.path.startswith("/api/"):
            return jsonify(error="You do not have permission to perform this action", code="forbidden"), 403
        return render_template("error.html", code=403, message="You do not have permission to view this page."), 403

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify(error="The requested record was not found", code="not_found"), 404
        return render_template("error.html", code=404, message="That page could not be found."), 404

    @app.errorhandler(413)
    def too_large(error):
        if request.path.startswith("/api/"):
            return jsonify(error="Upload is too large; maximum size is 5 MB", code="file_too_large"), 413
        return render_template("error.html", code=413, message="The uploaded file exceeds the 5 MB limit."), 413

    @app.errorhandler(500)
    def internal_error(error):
        db.session.rollback()
        if request.path.startswith("/api/"):
            return jsonify(error="An unexpected error occurred", code="internal_error"), 500
        return render_template("error.html", code=500, message="Something went wrong. Please try again."), 500

    @app.cli.command("create-admin")
    def create_admin():
        """Create the initial administrator with an interactive password prompt."""
        import getpass
        from .models import User
        from .extensions import db
        email = input("Administrator email: ").strip().lower()
        password = getpass.getpass("Password (minimum 12 characters): ")
        if len(password) < 12:
            raise SystemExit("Password must contain at least 12 characters.")
        if User.query.filter_by(email=email).first():
            raise SystemExit("An account with this email already exists.")
        user = User(email=email, role="admin")
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        print(f"Administrator {email} created.")

    @app.cli.command("create-employee-account")
    def create_employee_account():
        """Link login credentials to an existing, unlinked employee profile."""
        import getpass
        from .models import Employee, User
        email = input("Provisioned employee email: ").strip().lower()
        employee = Employee.query.filter_by(email=email, active=True).first()
        if not employee:
            raise SystemExit("No active employee profile exists for that email.")
        if employee.user_id or User.query.filter_by(email=email).first():
            raise SystemExit("That employee already has a linked account.")
        password = getpass.getpass("Initial password (minimum 12 characters): ")
        if len(password) < 12:
            raise SystemExit("Password must contain at least 12 characters.")
        user = User(email=email, role="employee")
        user.set_password(password)
        employee.user = user
        db.session.add(user)
        db.session.commit()
        print(f"Employee account for {email} created and linked.")

    @app.cli.command("init-db")
    def init_db():
        """Initialize a fresh database from the current models."""
        with app.app_context():
            db.create_all()
        print("Database tables are ready. Use flask db upgrade for migrations.")

    return app
