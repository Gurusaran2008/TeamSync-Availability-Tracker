from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import func
from .extensions import db
from .models import Department, Employee, User
from .security import audit, notify

auth_bp = Blueprint("auth", __name__)

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("pages.dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter(func.lower(User.email) == email).first()
        if user and user.check_password(password):
            login_user(user, remember=request.form.get("remember") == "on")
            flash("You're signed in. Your team workspace is ready.", "success")
            next_url = request.args.get("next", "")
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(url_for("pages.dashboard"))
        flash("Email or password is incorrect.", "error")
    return render_template("auth.html", mode="login")

@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("pages.dashboard"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or len(name) > 120 or "@" not in email or len(email) > 254:
            flash("Enter a valid name and email address.", "error")
        elif len(password) < 12:
            flash("Use a password with at least 12 characters.", "error")
        elif User.query.filter_by(email=email).first():
            flash("That email is already in use.", "error")
        elif Employee.query.filter_by(email=email).first():
            flash("This email belongs to a provisioned team profile. Ask an administrator to create your account.", "error")
        else:
            department = Department.query.order_by(Department.name).first()
            user = User(email=email, role="employee")
            user.set_password(password)
            employee = Employee(name=name, email=email, designation="Team member", department=department)
            db.session.add(employee)
            db.session.add(user)
            db.session.flush()
            user.employee = employee
            audit("employee.registered", "employee", employee.id, "New team member registration")
            for admin in User.query.filter_by(role="admin").all():
                notify(admin.id, "New team member", f"{name} joined the team.", "employee")
            db.session.commit()
            login_user(user)
            flash("Your profile is ready. Update your details when you're set.", "success")
            return redirect(url_for("pages.profile"))
    return render_template("auth.html", mode="register")

@auth_bp.post("/logout")
@login_required
def logout():
    logout_user()
    flash("You're signed out.", "info")
    return redirect(url_for("auth.login"))

@auth_bp.route("/account/password", methods=["GET", "POST"])
@login_required
def password():
    if request.method == "POST":
        old = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not current_user.check_password(old):
            flash("Your current password doesn't match.", "error")
        elif len(new) < 12:
            flash("Choose a password with at least 12 characters.", "error")
        elif new != confirm:
            flash("The new passwords don't match.", "error")
        else:
            current_user.set_password(new)
            audit("account.password_changed", "user", current_user.id)
            db.session.commit()
            flash("Password updated.", "success")
            return redirect(url_for("pages.profile"))
    return render_template("password.html")
