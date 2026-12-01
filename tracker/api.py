from __future__ import annotations
import csv
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
from flask import Blueprint, jsonify, request, send_file, current_app
from flask_login import current_user, login_required
from sqlalchemy import or_, func
from werkzeug.utils import secure_filename
from .extensions import db
from .models import (Employee, Department, AvailabilityEvent, LeaveRequest, WorkTask,
    Notification, AuditLog, AppSetting, User, utcnow)
from .security import admin_required, audit, notify, payload, save_avatar

api_bp = Blueprint("api", __name__, url_prefix="/api")
VALID_TASK_STATUS = {"pending", "ongoing", "completed"}
VALID_LEAVE_STATUS = {"pending", "approved", "rejected"}

def sync_scheduled_availability():
    """Apply current scheduled events to the persisted Boolean during API reads."""
    now = utcnow()
    changed = False
    for employee in Employee.query.filter_by(active=True).all():
        active = AvailabilityEvent.query.filter(
            AvailabilityEvent.employee_id == employee.id,
            AvailabilityEvent.start_date <= now,
            AvailabilityEvent.end_date >= now,
        ).order_by(AvailabilityEvent.start_date.desc(), AvailabilityEvent.created_at.desc()).first()
        if active:
            if active.prior_availability is None:
                active.prior_availability = bool(employee.is_available)
                changed = True
            if employee.is_available != active.is_available:
                employee.is_available = active.is_available
                employee.updated_at = now
                changed = True
        else:
            ended = AvailabilityEvent.query.filter(
                AvailabilityEvent.employee_id == employee.id,
                AvailabilityEvent.end_date < now,
                AvailabilityEvent.prior_availability.is_not(None),
            ).order_by(AvailabilityEvent.end_date.desc()).first()
            if ended and employee.is_available != ended.prior_availability:
                employee.is_available = ended.prior_availability
                employee.updated_at = now
                changed = True
    if changed:
        db.session.commit()

@api_bp.get("/team")
@login_required
def team_list():
    sync_scheduled_availability()
    q = Employee.query.filter_by(active=True)
    term = request.args.get("q", "").strip()
    dept = request.args.get("department", "").strip()
    status = request.args.get("availability", "").strip().lower()
    designation = request.args.get("designation", "").strip()
    skill = request.args.get("skill", "").strip()
    if term:
        q = q.filter(or_(Employee.name.ilike(f"%{term}%"), Employee.email.ilike(f"%{term}%"), Employee.designation.ilike(f"%{term}%")))
    if dept:
        q = q.join(Department).filter(Department.name == dept) if not dept.isdigit() else q.filter(Employee.department_id == int(dept))
    if designation:
        q = q.filter(Employee.designation.ilike(f"%{designation}%"))
    if status in {"available", "busy"}:
        q = q.filter(Employee.is_available == (status == "available"))
    if skill:
        q = q.filter(Employee.skills.ilike(f"%{skill}%"))
    sort = request.args.get("sort", "name")
    q = q.order_by(Employee.name.desc() if sort == "-name" else Employee.created_at.desc() if sort == "newest" else Employee.name.asc())
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 12, type=int)))
    result = q.paginate(page=page, per_page=per_page, error_out=False)
    return jsonify(items=[e.to_dict() for e in result.items], page=page, per_page=per_page,
        total=result.total, pages=result.pages)

@api_bp.post("/team")
@admin_required
def team_create():
    data, error = payload()
    if error: return error
    name, email = str(data.get("name", "")).strip(), str(data.get("email", "")).strip().lower()
    designation = str(data.get("designation", "")).strip()
    if not name or len(name) > 120 or not designation or len(designation) > 120 or "@" not in email or len(email) > 254:
        return jsonify(error="Name, designation and valid email are required", code="validation_error"), 422
    if Employee.query.filter(func.lower(Employee.email) == email).first():
        return jsonify(error="An employee with that email already exists", code="duplicate_email"), 409
    dep = None
    if data.get("department_id"):
        dep = db.session.get(Department, data["department_id"])
        if not dep: return jsonify(error="Department not found", code="invalid_department"), 422
    skills = data.get("skills", [])
    if not isinstance(skills, (str, list)): return jsonify(error="Skills must be a list or comma-separated string", code="validation_error"), 422
    employee = Employee(name=name, email=email, designation=designation, department=dep,
        skills=", ".join(skills) if isinstance(skills, list) else skills[:1000],
        projects=str(data.get("projects", ""))[:1000], responsibilities=str(data.get("responsibilities", ""))[:1000],
        timezone=str(data.get("timezone", "UTC"))[:64], capacity_hours=max(1, min(100, float(data.get("capacity_hours", 40) or 40))),
        is_available=bool(data.get("is_available", True)))
    db.session.add(employee)
    audit("employee.created", "employee", details=name)
    for user in User.query.filter_by(role="admin").all(): notify(user.id, "New team member", f"{name} was added to the team.", "employee")
    db.session.commit()
    return jsonify(item=employee.to_dict()), 201

@api_bp.put("/team/<int:employee_id>")
@login_required
def team_update(employee_id):
    employee = db.session.get(Employee, employee_id)
    if not employee: return jsonify(error="Employee not found", code="not_found"), 404
    if not current_user.is_admin and (not current_user.employee or current_user.employee.id != employee_id):
        return jsonify(error="You may only edit your own profile", code="forbidden"), 403
    data, error = payload()
    if error: return error
    for field, maxlen in [("name", 120), ("designation", 120), ("projects", 1000), ("responsibilities", 1000), ("timezone", 64)]:
        if field in data:
            val = str(data[field]).strip()
            if field in {"name", "designation"} and not val: return jsonify(error=f"{field.title()} cannot be empty", code="validation_error"), 422
            setattr(employee, field, val[:maxlen])
    if "email" in data:
        email = str(data["email"]).strip().lower()
        other = Employee.query.filter(func.lower(Employee.email) == email, Employee.id != employee.id).first()
        if "@" not in email or other: return jsonify(error="Invalid or already-used email", code="validation_error"), 422
        employee.email = email
    if "skills" in data:
        val = data["skills"]
        if not isinstance(val, (str, list)): return jsonify(error="Skills must be text or a list", code="validation_error"), 422
        employee.skills = ", ".join(val) if isinstance(val, list) else val[:1000]
    if current_user.is_admin:
        if "department_id" in data:
            employee.department = db.session.get(Department, data["department_id"]) if data["department_id"] else None
        if "capacity_hours" in data:
            try: employee.capacity_hours = max(1, min(100, float(data["capacity_hours"])))
            except (TypeError, ValueError): return jsonify(error="Capacity must be a number from 1 to 100", code="validation_error"), 422
    audit("employee.updated", "employee", employee.id)
    db.session.commit()
    return jsonify(item=employee.to_dict())

@api_bp.patch("/team/<int:employee_id>/availability")
@login_required
def team_availability(employee_id):
    employee = db.session.get(Employee, employee_id)
    if not employee: return jsonify(error="Employee not found", code="not_found"), 404
    if not current_user.is_admin and (not current_user.employee or current_user.employee.id != employee.id):
        return jsonify(error="You may only change your own availability", code="forbidden"), 403
    data, error = payload()
    if error: return error
    value = data.get("is_available")
    if not isinstance(value, bool): return jsonify(error="is_available must be a JSON Boolean", code="validation_error"), 422
    old = employee.is_available
    employee.is_available = value
    employee.updated_at = utcnow()
    audit("availability.changed", "employee", employee.id, f"{old} -> {value}")
    for recipient in User.query.all():
        if recipient.id != current_user.id:
            notify(recipient.id, "Availability updated", f"{employee.name} is now {'available' if value else 'busy'}.", "availability")
    db.session.commit()
    return jsonify(item=employee.to_dict(), message="Availability saved")

@api_bp.delete("/team/<int:employee_id>")
@admin_required
def team_delete(employee_id):
    employee = db.session.get(Employee, employee_id)
    if not employee: return jsonify(error="Employee not found", code="not_found"), 404
    name = employee.name
    employee.active = False
    audit("employee.archived", "employee", employee.id, name)
    db.session.commit()
    return jsonify(message=f"{name} was removed from the active team")

@api_bp.get("/team/<int:employee_id>")
@login_required
def team_detail(employee_id):
    employee = db.session.get(Employee, employee_id)
    if not employee or not employee.active: return jsonify(error="Employee not found", code="not_found"), 404
    return jsonify(item=employee.to_dict(include_history=True))

@api_bp.post("/team/<int:employee_id>/avatar")
@login_required
def upload_avatar(employee_id):
    employee = db.session.get(Employee, employee_id)
    if not employee or (not current_user.is_admin and (not current_user.employee or current_user.employee.id != employee_id)):
        return jsonify(error="Employee not found", code="not_found"), 404
    path, error = save_avatar(request.files.get("avatar"))
    if error: return jsonify(error=error, code="invalid_upload"), 422
    employee.avatar = path
    audit("employee.avatar_updated", "employee", employee.id)
    db.session.commit()
    return jsonify(item=employee.to_dict())

@api_bp.get("/departments")
@login_required
def departments_list():
    return jsonify(items=[{"id": d.id, "name": d.name, "description": d.description,
        "employee_count": len([e for e in d.employees if e.active])} for d in Department.query.order_by(Department.name).all()])

@api_bp.post("/departments")
@admin_required
def department_create():
    data, error = payload()
    if error: return error
    name = str(data.get("name", "")).strip()
    if not name or len(name) > 80: return jsonify(error="Department name is required (max 80 characters)", code="validation_error"), 422
    if Department.query.filter(func.lower(Department.name) == name.lower()).first(): return jsonify(error="Department already exists", code="duplicate_department"), 409
    item = Department(name=name, description=str(data.get("description", ""))[:240])
    db.session.add(item); audit("department.created", "department", details=name); db.session.commit()
    return jsonify(item={"id": item.id, "name": item.name, "description": item.description}), 201

@api_bp.delete("/departments/<int:department_id>")
@admin_required
def department_delete(department_id):
    item = db.session.get(Department, department_id)
    if not item: return jsonify(error="Department not found", code="not_found"), 404
    if item.employees: return jsonify(error="Move employees out of this department before deleting it", code="department_not_empty"), 409
    db.session.delete(item); audit("department.deleted", "department", department_id); db.session.commit()
    return jsonify(message="Department deleted")

@api_bp.get("/stats")
@login_required
def stats():
    sync_scheduled_availability()
    active = Employee.query.filter_by(active=True).all()
    total = len(active); available = sum(1 for e in active if e.is_available)
    tasks = WorkTask.query.filter(WorkTask.status != "completed").all()
    load = sum(t.estimate_hours or 0 for t in tasks)
    capacity = sum(e.capacity_hours or 0 for e in active)
    departments = []
    for d in Department.query.order_by(Department.name).all():
        members = [e for e in d.employees if e.active]
        if members: departments.append({"name": d.name, "total": len(members), "available": sum(e.is_available for e in members), "percent": round(100 * sum(e.is_available for e in members) / len(members))})
    return jsonify(total=total, available=available, busy=total-available,
        availability_percent=round(100*available/total) if total else 0,
        utilization_percent=round(100*load/capacity) if capacity else 0,
        workload_hours=round(load, 1), capacity_hours=round(capacity, 1),
        pending_leaves=LeaveRequest.query.filter_by(status="pending").count(),
        open_tasks=WorkTask.query.filter(WorkTask.status != "completed").count(), departments=departments)

@api_bp.get("/calendar")
@login_required
def calendar_list():
    start_raw = request.args.get("start")
    end_raw = request.args.get("end")
    q = AvailabilityEvent.query.outerjoin(Employee).filter(or_(AvailabilityEvent.employee_id.is_(None), Employee.active.is_(True)))
    if start_raw and end_raw:
        try:
            start = datetime.fromisoformat(start_raw); end = datetime.fromisoformat(end_raw)
            q = q.filter(AvailabilityEvent.start_date < end, AvailabilityEvent.end_date >= start)
        except ValueError: return jsonify(error="start and end must be ISO dates", code="validation_error"), 422
    return jsonify(items=[{"id": e.id, "employee_id": e.employee_id, "employee": e.employee.name if e.employee else "Everyone",
        "title": e.title, "start": e.start_date.isoformat(), "end": e.end_date.isoformat(),
        "event_type": e.event_type, "is_available": e.is_available, "recurring_rule": e.recurring_rule,
        "notes": e.notes} for e in q.order_by(AvailabilityEvent.start_date).limit(500).all()])

@api_bp.post("/calendar")
@login_required
def calendar_create():
    data, error = payload()
    if error: return error
    event_type = str(data.get("event_type", "availability"))
    employee_id = data.get("employee_id") or (current_user.employee.id if current_user.employee else None)
    global_event = current_user.is_admin and not employee_id and event_type in {"holiday", "meeting"}
    if not global_event and (not employee_id or (not current_user.is_admin and (not current_user.employee or employee_id != current_user.employee.id))):
        return jsonify(error="Select a team member; only administrators can create team-wide holidays or events", code="forbidden"), 403
    employee = db.session.get(Employee, employee_id) if employee_id else None
    if employee_id and not employee:
        return jsonify(error="Employee not found", code="not_found"), 404
    try:
        start, end = datetime.fromisoformat(data.get("start", "")), datetime.fromisoformat(data.get("end", ""))
    except (ValueError, TypeError): return jsonify(error="Start and end must be ISO date-time values", code="validation_error"), 422
    if end <= start: return jsonify(error="End must be after start", code="validation_error"), 422
    title = str(data.get("title", "")).strip()
    if not title or event_type not in {"availability", "leave", "holiday", "planned_leave", "meeting"}:
        return jsonify(error="Title or event type is invalid", code="validation_error"), 422
    available = data.get("is_available", event_type == "availability")
    if not isinstance(available, bool): return jsonify(error="is_available must be Boolean", code="validation_error"), 422
    rule = str(data.get("recurring_rule", ""))[:120]
    if rule not in {"", "weekly", "monthly"}:
        return jsonify(error="Recurrence must be weekly, monthly or none", code="validation_error"), 422
    duration = end - start
    created = []
    for occurrence in range(12 if rule else 1):
        if rule == "weekly": occurrence_start = start + timedelta(weeks=occurrence)
        elif rule == "monthly":
            import calendar
            month_index = start.month - 1 + occurrence
            year = start.year + month_index // 12
            month = month_index % 12 + 1
            day = min(start.day, calendar.monthrange(year, month)[1])
            occurrence_start = start.replace(year=year, month=month, day=day)
        else: occurrence_start = start
        event = AvailabilityEvent(employee_id=employee.id if employee else None, title=title[:140], start_date=occurrence_start,
            end_date=occurrence_start + duration, event_type=event_type, is_available=available,
            recurring_rule=rule or None, notes=str(data.get("notes", ""))[:500], created_by_id=current_user.id)
        db.session.add(event); created.append(event)
    audit("calendar.event_created", "availability_event", details=f"{title} ({rule or 'one-time'})")
    db.session.commit()
    return jsonify(item={"id": created[0].id, "title": created[0].title, "start": created[0].start_date.isoformat(), "end": created[0].end_date.isoformat()}, occurrences=len(created)), 201

@api_bp.delete("/calendar/<int:event_id>")
@login_required
def calendar_delete(event_id):
    event = db.session.get(AvailabilityEvent, event_id)
    if not event: return jsonify(error="Event not found", code="not_found"), 404
    if not current_user.is_admin and (not current_user.employee or event.employee_id != current_user.employee.id): return jsonify(error="Forbidden", code="forbidden"), 403
    db.session.delete(event); audit("calendar.event_deleted", "availability_event", event_id); db.session.commit()
    return jsonify(message="Event deleted")

@api_bp.get("/leaves")
@login_required
def leaves_list():
    q = LeaveRequest.query.order_by(LeaveRequest.created_at.desc())
    if not current_user.is_admin:
        if not current_user.employee: return jsonify(items=[])
        q = q.filter_by(employee_id=current_user.employee.id)
    return jsonify(items=[r.to_dict() for r in q.limit(200).all()])

@api_bp.post("/leaves")
@login_required
def leave_create():
    data, error = payload()
    if error: return error
    employee_id = data.get("employee_id") or (current_user.employee.id if current_user.employee else None)
    if not employee_id or (not current_user.is_admin and (not current_user.employee or employee_id != current_user.employee.id)):
        return jsonify(error="Invalid employee selection", code="forbidden"), 403
    try: start, end = date.fromisoformat(data.get("start_date", "")), date.fromisoformat(data.get("end_date", ""))
    except (ValueError, TypeError): return jsonify(error="Dates must use YYYY-MM-DD", code="validation_error"), 422
    reason = str(data.get("reason", "")).strip()
    if end < start or not reason: return jsonify(error="Select a valid date range and provide a reason", code="validation_error"), 422
    employee = db.session.get(Employee, employee_id)
    if not employee: return jsonify(error="Employee not found", code="not_found"), 404
    item = LeaveRequest(employee_id=employee.id, start_date=start, end_date=end, reason=reason[:500])
    db.session.add(item); db.session.flush()
    for admin in User.query.filter_by(role="admin").all(): notify(admin.id, "Leave request", f"{employee.name} requested leave {start} – {end}.", "leave")
    audit("leave.submitted", "leave_request", item.id); db.session.commit()
    return jsonify(item=item.to_dict()), 201

@api_bp.patch("/leaves/<int:leave_id>")
@admin_required
def leave_review(leave_id):
    item = db.session.get(LeaveRequest, leave_id)
    if not item: return jsonify(error="Leave request not found", code="not_found"), 404
    data, error = payload()
    if error: return error
    status = data.get("status")
    if status not in {"approved", "rejected"}: return jsonify(error="status must be approved or rejected", code="validation_error"), 422
    if item.status != "pending": return jsonify(error="This request has already been reviewed", code="already_reviewed"), 409
    item.status = status; item.reviewer_id = current_user.id; item.reviewed_at = utcnow()
    if status == "approved":
        start = datetime.combine(item.start_date, datetime.min.time()); end = datetime.combine(item.end_date + timedelta(days=1), datetime.min.time())
        db.session.add(AvailabilityEvent(employee_id=item.employee_id, title="Approved leave", start_date=start, end_date=end,
            event_type="leave", is_available=False, prior_availability=bool(item.employee.is_available), notes=item.reason, created_by_id=current_user.id))
        today = date.today()
        if item.start_date <= today <= item.end_date: item.employee.is_available = False
    if item.employee.user:
        notify(item.employee.user.id, f"Leave {status}", f"Your leave from {item.start_date} to {item.end_date} was {status}.", "leave")
    audit(f"leave.{status}", "leave_request", item.id); db.session.commit()
    return jsonify(item=item.to_dict())

@api_bp.get("/tasks")
@login_required
def tasks_list():
    q = WorkTask.query.order_by(WorkTask.due_date.is_(None), WorkTask.due_date, WorkTask.created_at.desc())
    if not current_user.is_admin:
        if not current_user.employee: return jsonify(items=[])
        q = q.filter_by(employee_id=current_user.employee.id)
    return jsonify(items=[t.to_dict() for t in q.limit(300).all()])

@api_bp.post("/tasks")
@admin_required
def task_create():
    data, error = payload()
    if error: return error
    title = str(data.get("title", "")).strip()
    if not title or len(title) > 160: return jsonify(error="Task title is required (max 160 characters)", code="validation_error"), 422
    try: estimate = max(0, min(168, float(data.get("estimate_hours", 0))))
    except (TypeError, ValueError): return jsonify(error="Estimate must be between 0 and 168 hours", code="validation_error"), 422
    status = data.get("status", "pending")
    if status not in VALID_TASK_STATUS: return jsonify(error="Task status is invalid", code="validation_error"), 422
    emp_id = data.get("employee_id") or None
    emp = db.session.get(Employee, emp_id) if emp_id else None
    if emp_id and not emp: return jsonify(error="Employee not found", code="not_found"), 404
    due = None
    try:
        if data.get("due_date"): due = date.fromisoformat(data["due_date"])
    except ValueError: return jsonify(error="due_date must be YYYY-MM-DD", code="validation_error"), 422
    item = WorkTask(title=title, description=str(data.get("description", ""))[:700], employee=emp,
        status=status, priority=data.get("priority", "normal") if data.get("priority") in {"low", "normal", "high", "urgent"} else "normal",
        estimate_hours=estimate, due_date=due, created_by_id=current_user.id)
    db.session.add(item); audit("task.created", "work_task", details=title); db.session.commit()
    if emp:
        load = sum(t.estimate_hours or 0 for t in WorkTask.query.filter_by(employee_id=emp.id).filter(WorkTask.status != "completed").all())
        if load > (emp.capacity_hours or 0):
            for admin in User.query.filter_by(role="admin").all():
                notify(admin.id, "Team overload alert", f"{emp.name} is assigned {load:g} hours against {emp.capacity_hours:g}h weekly capacity.", "workload")
            db.session.commit()
    return jsonify(item=item.to_dict()), 201

@api_bp.patch("/tasks/<int:task_id>")
@login_required
def task_update(task_id):
    item = db.session.get(WorkTask, task_id)
    if not item: return jsonify(error="Task not found", code="not_found"), 404
    if not current_user.is_admin and (not current_user.employee or item.employee_id != current_user.employee.id): return jsonify(error="Forbidden", code="forbidden"), 403
    data, error = payload()
    if error: return error
    if "status" in data:
        if data["status"] not in VALID_TASK_STATUS: return jsonify(error="Invalid task status", code="validation_error"), 422
        item.status = data["status"]
    if current_user.is_admin:
        if "employee_id" in data:
            item.employee = db.session.get(Employee, data["employee_id"]) if data["employee_id"] else None
        if "title" in data: item.title = str(data["title"]).strip()[:160]
        if "estimate_hours" in data:
            try: item.estimate_hours = max(0, min(168, float(data["estimate_hours"])))
            except (TypeError, ValueError): return jsonify(error="Estimate must be from 0 to 168", code="validation_error"), 422
    audit("task.updated", "work_task", item.id); db.session.commit()
    return jsonify(item=item.to_dict())

@api_bp.delete("/tasks/<int:task_id>")
@admin_required
def task_delete(task_id):
    item = db.session.get(WorkTask, task_id)
    if not item: return jsonify(error="Task not found", code="not_found"), 404
    db.session.delete(item); audit("task.deleted", "work_task", task_id); db.session.commit()
    return jsonify(message="Task removed")

@api_bp.get("/notifications")
@login_required
def notifications_list():
    q = Notification.query.filter(or_(Notification.user_id == current_user.id, Notification.user_id.is_(None))).order_by(Notification.created_at.desc())
    return jsonify(items=[n.to_dict() for n in q.limit(100).all()], unread=Notification.query.filter_by(user_id=current_user.id, is_read=False).count())

@api_bp.patch("/notifications/<int:item_id>/read")
@login_required
def notification_read(item_id):
    item = db.session.get(Notification, item_id)
    if not item or item.user_id not in (None, current_user.id): return jsonify(error="Notification not found", code="not_found"), 404
    item.is_read = True; db.session.commit()
    return jsonify(item=item.to_dict())

@api_bp.post("/announcements")
@admin_required
def announcement_create():
    data, error = payload()
    if error: return error
    title = str(data.get("title", "")).strip(); message = str(data.get("message", "")).strip()
    if not title or not message: return jsonify(error="Title and message are required", code="validation_error"), 422
    for user in User.query.filter_by(role="employee").all(): notify(user.id, title, message, "announcement")
    audit("announcement.created", "notification", details=title); db.session.commit()
    return jsonify(message="Announcement sent to team members"), 201

@api_bp.get("/analytics")
@login_required
def analytics_data():
    period = request.args.get("period", "weekly")
    if period not in {"weekly", "monthly", "yearly"}: return jsonify(error="period must be weekly, monthly or yearly", code="validation_error"), 422
    now = date.today()
    if period == "weekly": days, step, fmt = 7, 1, "%a"
    elif period == "monthly": days, step, fmt = 30, 3, "%d %b"
    else: days, step, fmt = 365, 30, "%b"
    items = []
    for offset in range(days-1, -1, -step):
        day = now - timedelta(days=offset)
        q = AvailabilityEvent.query.filter(AvailabilityEvent.start_date <= datetime.combine(day, datetime.max.time()), AvailabilityEvent.end_date >= datetime.combine(day, datetime.min.time()))
        # Current roster is the denominator; scheduled availability overrides the present-day state.
        members = Employee.query.filter_by(active=True).all()
        available = sum(1 for emp in members if (q.filter_by(employee_id=emp.id).order_by(AvailabilityEvent.created_at.desc()).first().is_available if q.filter_by(employee_id=emp.id).first() else emp.is_available))
        items.append({"label": day.strftime(fmt), "date": day.isoformat(), "available": available, "busy": max(0, len(members)-available), "total": len(members)})
    departments = stats().get_json().get("departments", [])
    return jsonify(period=period, trend=items, departments=departments)

@api_bp.get("/heatmap")
@login_required
def availability_heatmap():
    year = request.args.get("year", date.today().year, type=int)
    if not 2000 <= year <= 2100: return jsonify(error="Invalid year", code="validation_error"), 422
    members = Employee.query.filter_by(active=True).all()
    items = []
    start = date(year, 1, 1); end = date(year, 12, 31)
    for event in AvailabilityEvent.query.filter(AvailabilityEvent.start_date < datetime.combine(end+timedelta(days=1), datetime.min.time()), AvailabilityEvent.end_date >= datetime.combine(start, datetime.min.time())).all():
        day = max(event.start_date.date(), start)
        last = min(event.end_date.date(), end)
        while day <= last:
            if not (day == event.end_date.date() and event.end_date.time() == datetime.min.time()):
                items.append({"employee_id": event.employee_id, "date": day.isoformat(), "is_available": event.is_available, "event_type": event.event_type})
            day += timedelta(days=1)
    return jsonify(year=year, employee_count=len(members), events=items)

@api_bp.get("/export/team.csv")
@login_required
def export_csv():
    output = StringIO(); writer = csv.writer(output)
    writer.writerow(["name", "designation", "email", "department", "is_available", "skills", "projects", "capacity_hours"])
    for e in Employee.query.filter_by(active=True).order_by(Employee.name).all():
        writer.writerow([e.name, e.designation, e.email, e.department.name if e.department else "", str(bool(e.is_available)).lower(), e.skills, e.projects, e.capacity_hours])
    resp = current_app.response_class(output.getvalue(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = "attachment; filename=team-availability.csv"
    return resp

@api_bp.get("/export/team.xlsx")
@login_required
def export_xlsx():
    import pandas as pd
    rows = [e.to_dict() for e in Employee.query.filter_by(active=True).order_by(Employee.name).all()]
    frame = pd.DataFrame([{k: v for k, v in r.items() if k not in {"department_id", "updated_at", "created_at", "active"}} for r in rows])
    out = BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer: frame.to_excel(writer, index=False, sheet_name="Team")
    out.seek(0)
    return send_file(out, as_attachment=True, download_name="team-availability.xlsx", mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@api_bp.post("/import/team.csv")
@admin_required
def import_csv():
    file = request.files.get("file")
    if not file or not file.filename.lower().endswith(".csv"): return jsonify(error="Upload a CSV file", code="invalid_upload"), 422
    try:
        text = file.stream.read(1024*1024+1).decode("utf-8-sig")
        if len(text) > 1024*1024: return jsonify(error="CSV must be at most 1 MB", code="file_too_large"), 413
        rows = list(csv.DictReader(StringIO(text)))
        if len(rows) > 1000: return jsonify(error="CSV may contain at most 1,000 rows", code="too_many_rows"), 422
    except (UnicodeDecodeError, csv.Error): return jsonify(error="Could not read CSV", code="invalid_csv"), 422
    added, skipped = 0, 0
    seen_emails = set()
    for row in rows:
        name, email = row.get("name", "").strip(), row.get("email", "").strip().lower()
        if not name or "@" not in email or email in seen_emails or Employee.query.filter_by(email=email).first(): skipped += 1; continue
        seen_emails.add(email)
        availability_raw = row.get("is_available", "true").strip().lower()
        if availability_raw not in {"true", "1", "yes", "available", "false", "0", "no", "busy"}:
            return jsonify(error=f"Invalid is_available value for {email}; use true/false, 1/0, yes/no or available/busy", code="validation_error"), 422
        avail = availability_raw in {"true", "1", "yes", "available"}
        depname = row.get("department", "").strip()
        dep = Department.query.filter(func.lower(Department.name) == depname.lower()).first() if depname else None
        e = Employee(name=name[:120], email=email[:254], designation=row.get("designation", "Team member")[:120],
            department=dep, skills=row.get("skills", "")[:1000], projects=row.get("projects", "")[:1000], is_available=avail)
        db.session.add(e); added += 1
    audit("employee.csv_imported", "employee", details=f"Added {added}; skipped {skipped}"); db.session.commit()
    return jsonify(added=added, skipped=skipped, message=f"Imported {added} employees; skipped {skipped}."), 200

@api_bp.get("/reports/availability.pdf")
@login_required
def report_pdf():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    out = BytesIO(); doc = SimpleDocTemplate(out, pagesize=letter)
    members = Employee.query.filter_by(active=True).order_by(Employee.name).all()
    data = [["Team member", "Role", "Department", "Availability", "Capacity"]]
    for e in members:
        load = sum(t.estimate_hours or 0 for t in e.tasks if t.status != "completed")
        data.append([e.name, e.designation, e.department.name if e.department else "—", "Available" if e.is_available else "Busy", f"{load:g}/{e.capacity_hours:g}h"])
    table = Table(data, repeatRows=1, colWidths=[130, 130, 110, 75, 75])
    table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#142c38")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("GRID", (0,0), (-1,-1), .4, colors.HexColor("#dce6e3")), ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#f4f8f6")]), ("FONTSIZE", (0,0), (-1,-1), 8), ("PADDING", (0,0), (-1,-1), 7)]))
    styles = getSampleStyleSheet()
    doc.build([Paragraph("Team Availability Report", styles["Title"]), Paragraph(f"Generated {date.today().isoformat()} · {len(members)} active team members", styles["Normal"]), Spacer(1, 18), table])
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"availability-report-{date.today().isoformat()}.pdf", mimetype="application/pdf")

@api_bp.get("/audit")
@admin_required
def audit_list():
    page = max(1, request.args.get("page", 1, type=int))
    result = AuditLog.query.order_by(AuditLog.created_at.desc()).paginate(page=page, per_page=50, error_out=False)
    return jsonify(items=[{"id": l.id, "actor": l.user.email if l.user else "System", "action": l.action,
        "entity": l.entity, "entity_id": l.entity_id, "details": l.details,
        "ip_address": l.ip_address, "created_at": l.created_at.isoformat()} for l in result.items], total=result.total, pages=result.pages)

@api_bp.get("/settings")
@login_required
def settings_get():
    if not current_user.is_admin: return jsonify(error="Administrator access required", code="forbidden"), 403
    return jsonify(items={s.key: s.value for s in AppSetting.query.all()}, timezones=["UTC", "America/Los_Angeles", "America/Chicago", "America/New_York", "Europe/London", "Europe/Paris", "Asia/Kolkata", "Asia/Tokyo", "Australia/Sydney"])

@api_bp.put("/settings")
@admin_required
def settings_put():
    data, error = payload()
    if error: return error
    allowed = {"organization_name", "default_timezone", "overload_threshold"}
    for key, value in data.items():
        if key not in allowed: return jsonify(error=f"Setting not supported: {key}", code="validation_error"), 422
        item = db.session.get(AppSetting, key) or AppSetting(key=key, value="")
        item.value = str(value)[:500]; db.session.add(item)
    audit("settings.updated", "settings"); db.session.commit()
    return jsonify(message="Settings saved")

@api_bp.get("/team/compare")
@login_required
def compare_team():
    ids = request.args.getlist("id", type=int)[:4]
    if not ids: return jsonify(error="Provide up to four employee ids", code="validation_error"), 422
    members = Employee.query.filter(Employee.id.in_(ids), Employee.active.is_(True)).all()
    return jsonify(items=[e.to_dict() for e in members])
