from fastapi.testclient import TestClient
from app import app

client = TestClient(app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_leave_missing_fields():
    response = client.post("/api/v1/drafts/analyze", json={
        "request_type": "leave_substitution",
        "payload": {"name": "Dr. Meera", "date": "2026-12-24", "leave_type": "casual"},
    })
    assert response.status_code == 200
    assert "affected_classes" in response.json()["missing_fields"]


def test_invalid_date():
    response = client.post("/api/v1/drafts/analyze", json={
        "request_type": "leave_substitution",
        "payload": {
            "name": "Dr. Meera", "date": "not-a-date", "leave_type": "casual",
            "affected_classes": [{"time": "10:00-11:00", "subject": "CS301", "semester": "3", "section": "A"}],
            "substitution": "EMP1117",
        },
    })
    assert response.status_code == 422


def test_av_unavailable():
    from app import availability
    result = availability("av_support", {"equipment": ["microphone"]})
    assert result["available"] is False


def test_leave_erp_adapter():
    from app import erp_payload
    payload = erp_payload("leave_substitution", {
        "name": "Dr. Meera", "leave_type": "casual", "date": "2026-12-24",
        "affected_classes": [{"time": "10:00-11:00", "subject": "CS301", "semester": "3", "section": "A"}],
        "substitution": "EMP1117",
    })
    assert set(payload) == {"name", "leave_type", "date", "affected_classes", "substitution"}
