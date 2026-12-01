import io
from pathlib import Path
from datetime import date
import pytest
from PIL import Image
from tracker import create_app
from tracker.extensions import db
from tracker.models import User, Employee, Department, AvailabilityEvent, LeaveRequest

@pytest.fixture()
def app():
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "test-secret", "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "UPLOAD_FOLDER": "/tmp/teamline-test-uploads"})
    with app.app_context():
        db.create_all()
        dep = Department(name="Engineering")
        admin = User(email="admin@example.com", role="admin")
        admin.set_password("Safe-test-password-2026")
        employee_user = User(email="person@example.com", role="employee")
        employee_user.set_password("Safe-test-password-2026")
        emp = Employee(name="Taylor Morgan", email="person@example.com", designation="Engineer", department=dep)
        db.session.add_all([dep, admin, employee_user, emp])
        db.session.flush()
        employee_user.employee = emp
        db.session.commit()
        yield app
        db.session.remove()
        db.drop_all()

@pytest.fixture()
def client(app):
    return app.test_client()

def login(client, email="admin@example.com"):
    response = client.post("/login", data={"email": email, "password": "Safe-test-password-2026"}, follow_redirects=False)
    assert response.status_code == 302

def test_health_and_unauthenticated_api_json(client):
    assert client.get("/health").json["status"] == "ok"
    response = client.get("/api/team")
    assert response.status_code == 401
    assert response.is_json and response.json["code"] == "unauthorized"

def test_boolean_availability_persists_and_validates(client, app):
    login(client)
    with app.app_context():
        employee_id = Employee.query.filter_by(email="person@example.com").first().id
    response = client.patch(f"/api/team/{employee_id}/availability", json={"is_available": False})
    assert response.status_code == 200
    assert response.json["item"]["is_available"] is False
    with app.app_context():
        db.session.expire_all()
        assert db.session.get(Employee, employee_id).is_available is False
    assert client.patch(f"/api/team/{employee_id}/availability", json={"is_available": "false"}).status_code == 422

def test_employee_cannot_change_another_person_availability(client, app):
    login(client, "person@example.com")
    with app.app_context():
        dep = Department.query.first()
        other = Employee(name="Sam Rivera", email="sam@example.com", designation="Designer", department=dep)
        db.session.add(other); db.session.commit(); other_id = other.id
    response = client.patch(f"/api/team/{other_id}/availability", json={"is_available": False})
    assert response.status_code == 403

def test_admin_employee_crud_and_filter(client, app):
    login(client)
    response = client.post("/api/team", json={"name":"Avery Park", "email":"avery@example.com", "designation":"Analyst", "skills":["SQL", "Research"]})
    assert response.status_code == 201
    employee_id = response.json["item"]["id"]
    assert response.json["item"]["is_available"] is True
    filtered = client.get("/api/team?skill=SQL")
    assert filtered.json["total"] == 1
    assert client.put(f"/api/team/{employee_id}", json={"designation":"Senior Analyst"}).json["item"]["designation"] == "Senior Analyst"
    assert client.delete(f"/api/team/{employee_id}").status_code == 200
    assert client.get(f"/api/team/{employee_id}").status_code == 404

def test_employee_self_registration_creates_a_new_profile(client, app):
    response = client.post("/register", data={"name":"Casey Lee", "email":"casey@example.com", "password":"Another-safe-pass-2026"})
    assert response.status_code == 302
    with app.app_context():
        emp = Employee.query.filter_by(email="casey@example.com").one()
        assert emp.user is not None and emp.name == "Casey Lee"

def test_registration_cannot_claim_an_existing_unlinked_employee(client, app):
    with app.app_context():
        db.session.add(Employee(name="Protected Profile", email="claim@example.com", designation="Engineer"))
        db.session.commit()
    response = client.post("/register", data={"name":"Impersonator", "email":"claim@example.com", "password":"Another-safe-pass-2026"})
    assert response.status_code == 200
    with app.app_context():
        assert User.query.filter_by(email="claim@example.com").first() is None
        assert Employee.query.filter_by(email="claim@example.com").one().name == "Protected Profile"

def test_department_and_global_calendar_event(client):
    login(client)
    dep = client.post("/api/departments", json={"name":"Design"})
    assert dep.status_code == 201
    event = client.post("/api/calendar", json={"title":"Company holiday", "event_type":"holiday",
        "start":"2030-01-01T00:00:00", "end":"2030-01-02T00:00:00", "recurring_rule":""})
    assert event.status_code == 201
    items = client.get("/api/calendar").json["items"]
    assert any(row["employee"] == "Everyone" for row in items)

def test_weekly_recurring_calendar_events_expand_to_twelve(client):
    login(client)
    event = client.post("/api/calendar", json={"employee_id": 1, "title": "Weekly focus",
        "event_type": "availability", "start": "2031-01-06T09:00:00",
        "end": "2031-01-06T10:00:00", "recurring_rule": "weekly"})
    assert event.status_code == 201
    assert event.json["occurrences"] == 12
    items = client.get("/api/calendar?start=2031-01-01T00:00:00&end=2031-04-01T00:00:00").json["items"]
    occurrences = [row for row in items if row["title"] == "Weekly focus"]
    assert len(occurrences) == 12
    assert occurrences[1]["start"].startswith("2031-01-13")

def test_avatar_upload_is_saved_and_served_from_upload_store(client, app, tmp_path):
    login(client)
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    image = Image.new("RGB", (8, 8), color="teal")
    content = io.BytesIO()
    image.save(content, format="PNG")
    content.seek(0)
    response = client.post("/api/team/1/avatar", data={"avatar": (content, "portrait.png")},
        content_type="multipart/form-data")
    assert response.status_code == 200
    avatar = response.json["item"]["avatar"]
    filename = avatar.rsplit("/", 1)[-1]
    assert (Path(tmp_path) / filename).is_file()
    served = client.get(f"/uploads/{filename}")
    assert served.status_code == 200 and served.mimetype == "image/png"
    assert client.get("/uploads/%2e%2e%2fsecret.png").status_code == 404

def test_leave_review_syncs_current_availability(client, app):
    login(client)
    with app.app_context():
        employee = Employee.query.filter_by(email="person@example.com").one()
        employee_id = employee.id
    created = client.post("/api/leaves", json={"employee_id":employee_id,
        "start_date":date.today().isoformat(),"end_date":date.today().isoformat(),"reason":"Personal leave"})
    assert created.status_code == 201
    reviewed = client.patch(f"/api/leaves/{created.json['item']['id']}", json={"status":"approved"})
    assert reviewed.status_code == 200
    with app.app_context():
        assert db.session.get(Employee, employee_id).is_available is False
        assert AvailabilityEvent.query.filter_by(employee_id=employee_id, event_type="leave").count() == 1

def test_ended_scheduled_event_restores_previous_boolean(client, app):
    login(client)
    with app.app_context():
        employee = Employee.query.filter_by(email="person@example.com").one()
        employee.is_available = False
        db.session.add(AvailabilityEvent(employee_id=employee.id, title="Past focus block",
            start_date=__import__('datetime').datetime(2020, 1, 1), end_date=__import__('datetime').datetime(2020, 1, 2),
            event_type="availability", is_available=True, prior_availability=True))
        db.session.commit()
        employee_id = employee.id
    assert client.get("/api/stats").status_code == 200
    with app.app_context():
        assert db.session.get(Employee, employee_id).is_available is True

def test_admin_only_access_and_error_shapes(client):
    login(client, "person@example.com")
    assert client.post("/api/team", json={"name":"Bad", "email":"bad@example.com", "designation":"None"}).status_code == 403
    assert client.get("/api/audit").status_code == 403
    assert client.get("/api/analytics?period=daily").json["code"] == "validation_error"

def test_csv_import_and_exports(client):
    login(client)
    csvfile = (io.BytesIO(b"name,email,designation,department,is_available,skills\nJordan,jo@example.com,Designer,,false,UX"), "people.csv")
    result = client.post("/api/import/team.csv", data={"file":csvfile}, content_type="multipart/form-data")
    assert result.status_code == 200 and result.json["added"] == 1
    assert client.get("/api/export/team.csv").status_code == 200
    assert client.get("/api/export/team.xlsx").mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert client.get("/api/reports/availability.pdf").mimetype == "application/pdf"

def test_csv_import_rejects_invalid_availability_boolean(client):
    login(client)
    csvfile = (io.BytesIO(b"name,email,designation,is_available\nJordan,jordan@example.com,Designer,maybe\n"), "people.csv")
    result = client.post("/api/import/team.csv", data={"file":csvfile}, content_type="multipart/form-data")
    assert result.status_code == 422
    assert result.json["code"] == "validation_error"

def test_heatmap_expands_multi_day_events(client):
    login(client)
    result = client.post("/api/calendar", json={"title":"Two-day workshop", "event_type":"meeting",
        "start":"2032-06-10T09:00:00", "end":"2032-06-12T00:00:00"})
    assert result.status_code == 201
    items = client.get("/api/heatmap?year=2032").json["events"]
    dates = {x["date"] for x in items if x["event_type"] == "meeting"}
    assert dates == {"2032-06-10", "2032-06-11"}

def test_openapi_docs_and_pages(client):
    login(client)
    assert client.get("/api/docs").json["openapi"] == "3.0.3"
    assert client.get("/").status_code == 200
    assert client.get("/analytics").status_code == 200
