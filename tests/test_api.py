"""Integration tests for ClauseGuard FastAPI REST endpoints."""

from __future__ import annotations

import io
from types import SimpleNamespace

import docx
import pytest
from fastapi.testclient import TestClient

from app import agent
from app.main import MAX_FILE_SIZE_BYTES, app
from app.models import AI_DISCLAIMER


def _make_docx_bytes(lines: list[str]) -> bytes:
    document = docx.Document()
    for line in lines:
        document.add_paragraph(line)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    return TestClient(app)


def test_health_endpoints(client):
    r1 = client.get("/health")
    assert r1.status_code == 200
    assert r1.json()["status"] == "ok"

    r2 = client.get("/api/health")
    assert r2.status_code == 200
    assert r2.json()["storage_backend"] == "local"


def test_upload_validation_errors(client):
    # Wrong extension
    bad_type = client.post(
        "/api/contracts",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_type.status_code == 400
    assert "Unsupported file type" in bad_type.json()["detail"]

    # Empty file
    empty = client.post(
        "/api/contracts",
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert empty.status_code == 400

    # Over 10 MB
    oversize = client.post(
        "/api/contracts",
        files={"file": ("huge.pdf", b"x" * (MAX_FILE_SIZE_BYTES + 1), "application/pdf")},
    )
    assert oversize.status_code == 413
    assert "10 MB" in oversize.json()["detail"]


def test_contract_analyse_email_notes_and_chat_flow(client, monkeypatch):
    docx_bytes = _make_docx_bytes([
        "Master Services Agreement between Northwind Ltd and Solo Dev LLC.",
        "Payment terms: $2,500 monthly Net 30.",
        "Contractor accepts unlimited liability and Client may terminate immediately without notice.",
    ])

    # Upload
    upload_res = client.post(
        "/api/contracts",
        files={
            "file": (
                "msa.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert upload_res.status_code == 201
    contract_id = upload_res.json()["contract_id"]
    assert upload_res.json()["overall_risk"] == "Not analysed"

    # List & Get
    list_res = client.get("/api/contracts")
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1

    get_res = client.get(f"/api/contracts/{contract_id}")
    assert get_res.status_code == 200
    assert get_res.json()["filename"] == "msa.docx"

    # Mock Gemini calls for analyse & email
    def fake_gemini_json(prompt, schema):
        if schema.__name__ == "ContractSummary":
            return {
                "parties": ["Northwind Ltd", "Solo Dev LLC"],
                "effective_date": "Not specified",
                "term": "Monthly",
                "payment_terms": "$2,500 monthly Net 30",
                "key_obligations": ["Deliver software development services"],
                "termination": "Immediate termination without notice",
            }
        return {
            "flags": [
                {
                    "clause_text": "Contractor accepts unlimited liability",
                    "category": "Unlimited Liability",
                    "severity": "High",
                    "reason": "No cap on liability.",
                    "safer_alternative": "Cap liability at 12 months of fees.",
                }
            ]
        }

    monkeypatch.setattr(agent, "_call_gemini_json", fake_gemini_json)
    monkeypatch.setattr(
        agent,
        "_call_gemini_text",
        lambda prompt: "Subject: Contract Feedback\n\nPlease cap liability and add 30 days termination notice.",
    )

    # Analyse
    analyse_res = client.post(f"/api/contracts/{contract_id}/analyse")
    assert analyse_res.status_code == 200
    body = analyse_res.json()
    assert body["disclaimer"] == AI_DISCLAIMER
    assert body["risk_report"]["overall_risk"] == "High"
    categories = {f["category"] for f in body["risk_report"]["flags"]}
    assert "Unlimited Liability" in categories
    assert "Termination Without Notice" in categories

    # Generate email
    email_res = client.post(f"/api/contracts/{contract_id}/email")
    assert email_res.status_code == 200
    assert "Contract Feedback" in email_res.json()["email"]
    assert AI_DISCLAIMER in email_res.json()["email"]

    # Case notes CRUD + search
    note_res = client.post(
        f"/api/contracts/{contract_id}/notes",
        json={"content": "Negotiate 30-day termination notice."},
    )
    assert note_res.status_code == 201
    note_id = note_res.json()["note_id"]

    notes_list = client.get(f"/api/contracts/{contract_id}/notes")
    assert notes_list.status_code == 200
    assert len(notes_list.json()) == 1

    upd = client.put(
        f"/api/contracts/{contract_id}/notes/{note_id}",
        json={"content": "Client agreed to 30-day notice period."},
    )
    assert upd.status_code == 200
    assert "30-day notice period" in upd.json()["content"]

    search = client.get("/api/notes/search", params={"q": "notice period"})
    assert search.status_code == 200
    assert len(search.json()) == 1

    del_note = client.delete(f"/api/contracts/{contract_id}/notes/{note_id}")
    assert del_note.status_code == 200

    # Chat with mocked ADK Runner
    class FakeRunner:
        def __init__(self, **kwargs):
            pass

        async def run_async(self, **kwargs):
            yield SimpleNamespace(
                is_final_response=lambda: True,
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text="Currently the contract allows termination without notice.")]
                ),
            )

    monkeypatch.setattr(agent, "Runner", FakeRunner)

    chat_res = client.post(
        "/api/chat",
        json={"contract_id": contract_id, "message": "What happens if I terminate early?"},
    )
    assert chat_res.status_code == 200
    assert "termination without notice" in chat_res.json()["reply"]
    assert AI_DISCLAIMER in chat_res.json()["reply"]

    # Delete contract
    del_contract = client.delete(f"/api/contracts/{contract_id}")
    assert del_contract.status_code == 200
    assert client.get(f"/api/contracts/{contract_id}").status_code == 404


def test_frontend_static_assets_served(client):
    index_res = client.get("/")
    assert index_res.status_code == 200
    assert "ClauseGuard" in index_res.text
    assert "/static/app.js" in index_res.text

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    assert "AI assistance, not legal advice." in js_res.text

    css_res = client.get("/static/styles.css")
    assert css_res.status_code == 200


def test_empty_docx_returns_422_on_analyse(client):
    empty_docx = _make_docx_bytes([])
    upload_res = client.post(
        "/api/contracts",
        files={
            "file": (
                "scanned.docx",
                empty_docx,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert upload_res.status_code == 201
    cid = upload_res.json()["contract_id"]

    analyse_res = client.post(f"/api/contracts/{cid}/analyse")
    assert analyse_res.status_code == 422
    assert "extract readable text" in analyse_res.json()["detail"].lower()
