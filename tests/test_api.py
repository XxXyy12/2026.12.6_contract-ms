"""API 冒烟测试：上传 → 归档 → 检索 → 脱敏。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

REVIEWER = {"X-API-Key": "dev-reviewer-key"}
VIEWER = {"X-API-Key": "dev-viewer-key"}


def test_upload_archive_and_retrieve(purchase_text):
    with TestClient(app) as client:
        response = client.post(
            "/api/files/upload",
            headers=REVIEWER,
            files={"file": ("purchase_001.txt", purchase_text.encode("utf-8"), "text/plain")},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "archived"
        result = body["result"]
        assert result["extracted"]["party_a"]["value"] == "北京星辰科技有限公司"
        assert result["archive_uri"]

        file_id = body["file_id"]
        detail = client.get(f"/api/contracts/{file_id}", headers=REVIEWER)
        assert detail.status_code == 200
        assert detail.json()["fields"]["total_amount"]["value"] == "1200000"

        masked = client.get(f"/api/contracts/{file_id}", headers=VIEWER)
        assert masked.status_code == 200
        assert masked.json()["fields"]["party_a"]["value"] != "北京星辰科技有限公司"

        listing = client.get("/api/contracts", headers=VIEWER, params={"q": "星辰"})
        assert listing.status_code == 200
        assert any(item["file_id"] == file_id for item in listing.json())

        audit = client.get(f"/api/contracts/{file_id}/audit", headers=REVIEWER)
        assert audit.status_code == 200
        assert audit.json()["audit_trail"]


def test_upload_requires_valid_api_key(purchase_text):
    with TestClient(app) as client:
        response = client.post(
            "/api/files/upload",
            headers={"X-API-Key": "wrong-key"},
            files={"file": ("x.txt", purchase_text.encode("utf-8"), "text/plain")},
        )
        assert response.status_code == 401


def test_health_endpoint():
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["app"] == "contract-ms"


def test_root_redirects_to_ui():
    with TestClient(app) as client:
        response = client.get("/", follow_redirects=False)
        assert response.status_code in (307, 308)
        assert response.headers["location"] == "/ui/"


def test_ui_page_served():
    with TestClient(app) as client:
        response = client.get("/ui/")
        assert response.status_code == 200
        assert "合同智能归档" in response.text
        assert "/api/files/upload" in response.text
        assert "/api/review/" in response.text
        assert "已识别的文件" in response.text
        assert "/api/contracts?" in response.text


def test_review_task_and_resume_via_api(monkeypatch, purchase_text):
    from app.config import get_settings
    from app.services import llm_service

    def fake_extract(text, pages, schema, field_names=None, feedback=None, model=None):
        specs = schema.get("fields", []) if isinstance(schema, dict) else []
        names = field_names or [f["name"] for f in specs]
        return {
            name: {
                "value": "待复核值",
                "evidence_quote": "原文中不存在",
                "page": 1,
                "confidence": 0.3,
                "source": "llm",
                "reason": None,
            }
            for name in names
        }

    monkeypatch.setattr(llm_service, "extract_fields", fake_extract)
    monkeypatch.setattr(get_settings(), "max_retries", 0)

    with TestClient(app) as client:
        uploaded = client.post(
            "/api/files/upload",
            headers=REVIEWER,
            files={"file": ("purchase_001.txt", purchase_text.encode("utf-8"), "text/plain")},
        )
        assert uploaded.status_code == 200, uploaded.text
        body = uploaded.json()
        assert body["result"]["interrupt"] is not None
        thread_id = body["thread_id"]

        tasks = client.get("/api/review/tasks", headers=REVIEWER)
        assert tasks.status_code == 200
        assert any(task["thread_id"] == thread_id for task in tasks.json())

        resumed = client.post(
            f"/api/review/{thread_id}/resume",
            headers=REVIEWER,
            json={
                "action": "approve",
                "fields": {"party_a": "北京星辰科技有限公司"},
                "comment": "已核对原件",
            },
        )
        assert resumed.status_code == 200, resumed.text
        result = resumed.json()
        assert result["status"] == "archived"
        assert result["extracted"]["party_a"]["source"] == "human"
