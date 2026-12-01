from __future__ import annotations

from datetime import datetime, timezone
import secrets
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash
from .extensions import db


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="employee")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    employee = db.relationship("Employee", back_populates="user", uselist=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        return self.role == "admin"


class Department(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    description = db.Column(db.String(240), default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    employees = db.relationship("Employee", back_populates="department")


class Employee(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    designation = db.Column(db.String(120), nullable=False, default="Team member")
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    avatar = db.Column(db.String(255))
    share_token = db.Column(db.String(48), nullable=False, unique=True, index=True, default=lambda: secrets.token_urlsafe(24))
    is_available = db.Column(db.Boolean, nullable=False, default=True, index=True)
    department_id = db.Column(db.Integer, db.ForeignKey("department.id", ondelete="SET NULL"), index=True)
    skills = db.Column(db.Text, nullable=False, default="")
    projects = db.Column(db.Text, nullable=False, default="")
    responsibilities = db.Column(db.Text, nullable=False, default="")
    timezone = db.Column(db.String(64), nullable=False, default="UTC")
    capacity_hours = db.Column(db.Float, nullable=False, default=40)
    active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), unique=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    department = db.relationship("Department", back_populates="employees")
    user = db.relationship("User", back_populates="employee", uselist=False)
    events = db.relationship("AvailabilityEvent", back_populates="employee", cascade="all, delete-orphan")
    tasks = db.relationship("WorkTask", back_populates="employee")
    leave_requests = db.relationship("LeaveRequest", back_populates="employee", cascade="all, delete-orphan")

    def skill_list(self):
        return [x.strip() for x in (self.skills or "").split(",") if x.strip()]

    def project_list(self):
        return [x.strip() for x in (self.projects or "").split(",") if x.strip()]

    def to_dict(self, include_history=False):
        current_load = sum(t.estimate_hours or 0 for t in self.tasks if t.status != "completed")
        data = {
            "id": self.id, "name": self.name, "designation": self.designation,
            "email": self.email, "avatar": self.avatar, "is_available": bool(self.is_available),
            "status": "AVAILABLE" if self.is_available else "BUSY",
            "department": self.department.name if self.department else "Unassigned",
            "department_id": self.department_id, "skills": self.skill_list(),
            "projects": self.project_list(), "responsibilities": self.responsibilities,
            "timezone": self.timezone, "capacity_hours": self.capacity_hours,
            "workload_hours": current_load,
            "capacity_percent": round(current_load / self.capacity_hours * 100) if self.capacity_hours else 0,
            "active": self.active, "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat()
        }
        if include_history:
            data["availability_history"] = [{"id": e.id, "title": e.title,
                "start": e.start_date.isoformat(), "end": e.end_date.isoformat(),
                "is_available": e.is_available, "event_type": e.event_type}
                for e in AvailabilityEvent.query.filter_by(employee_id=self.id)
                .order_by(AvailabilityEvent.start_date.desc()).limit(30).all()]
        return data


class AvailabilityEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey("employee.id", ondelete="CASCADE"), nullable=True, index=True)
    title = db.Column(db.String(140), nullable=False)
    start_date = db.Column(db.DateTime, nullable=False, index=True)
    end_date = db.Column(db.DateTime, nullable=False, index=True)
    event_type = db.Column(db.String(24), nullable=False, default="availability")
    is_available = db.Column(db.Boolean, nullable=False, default=True)
    prior_availability = db.Column(db.Boolean)
    recurring_rule = db.Column(db.String(120))
    notes = db.Column(db.String(500), default="")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    employee = db.relationship("Employee", back_populates="events")


class LeaveRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey("employee.id", ondelete="CASCADE"), nullable=False, index=True)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"))
    reviewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    employee = db.relationship("Employee", back_populates="leave_requests")
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    def to_dict(self):
        return {"id": self.id, "employee_id": self.employee_id,
                "employee": self.employee.name, "start_date": self.start_date.isoformat(),
                "end_date": self.end_date.isoformat(), "reason": self.reason,
                "status": self.status, "created_at": self.created_at.isoformat()}


class WorkTask(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.String(700), default="")
    employee_id = db.Column(db.Integer, db.ForeignKey("employee.id", ondelete="SET NULL"), index=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    priority = db.Column(db.String(16), nullable=False, default="normal")
    estimate_hours = db.Column(db.Float, nullable=False, default=0)
    due_date = db.Column(db.Date)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    employee = db.relationship("Employee", back_populates="tasks")

    def to_dict(self):
        return {"id": self.id, "title": self.title, "description": self.description,
                "employee_id": self.employee_id, "employee": self.employee.name if self.employee else "Unassigned",
                "status": self.status, "priority": self.priority,
                "estimate_hours": self.estimate_hours,
                "due_date": self.due_date.isoformat() if self.due_date else None}


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), index=True)
    title = db.Column(db.String(140), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    category = db.Column(db.String(30), nullable=False, default="system")
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    user = db.relationship("User")

    def to_dict(self):
        return {"id": self.id, "title": self.title, "message": self.message,
                "category": self.category, "is_read": self.is_read,
                "created_at": self.created_at.isoformat()}


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), index=True)
    action = db.Column(db.String(80), nullable=False, index=True)
    entity = db.Column(db.String(60), nullable=False)
    entity_id = db.Column(db.Integer)
    details = db.Column(db.String(700), default="")
    ip_address = db.Column(db.String(48))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    user = db.relationship("User")


class AppSetting(db.Model):
    key = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.String(500), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
