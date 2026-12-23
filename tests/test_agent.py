"""Unit tests for ClauseGuard ADK agent tools (with Gemini calls mocked)."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import docx
import pytest

from app import agent, storage
from app.models import AI_DISCLAIMER, ContractRecord


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    document = docx.Document()
    for p in paragraphs:
        document.add_paragraph(p)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _seed_docx_contract(tmp_path, monkeypatch, text_lines: list[str]) -> ContractRecord:
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    raw = _make_docx_bytes(text_lines)
    s3_key = storage.upload_contract_file(
        "c-agent-1",
        "consulting.docx",
        raw,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    record = ContractRecord(
        contract_id="c-agent-1",
        filename="consulting.docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        file_size=len(raw),
        s3_key=s3_key,
        uploaded_at="2026-12-08T12:00:00+00:00",
    )
    return storage.save_contract(record)


def test_extract_contract_text_docx_and_empty_error(tmp_path, monkeypatch):
    _seed_docx_contract(
        tmp_path,
        monkeypatch,
        [
            "Consulting Agreement between Acme Corp and Jane Doe.",
            "Contractor accepts unlimited liability for any losses.",
        ],
    )
    res = agent.extract_contract_text("c-agent-1")
    assert res["contract_id"] == "c-agent-1"
    assert "Acme Corp" in res["text_preview"]
    assert res["disclaimer"] == AI_DISCLAIMER

    # Empty DOCX raises EmptyContractTextError
    with pytest.raises(agent.EmptyContractTextError):
        agent.extract_text_from_bytes(
            "empty.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            _make_docx_bytes([]),
        )


def test_summarise_flag_notes_and_email_with_mocked_gemini(tmp_path, monkeypatch):
    _seed_docx_contract(
        tmp_path,
        monkeypatch,
        [
            "Services Agreement effective January 1, 2027 between Beta LLC and Alex Studio.",
            "Fee is $4,000 due Net 30.",
            "Consultant accepts unlimited liability and may be terminated immediately without notice.",
        ],
    )

    def fake_gemini_json(prompt, schema):
        if schema.__name__ == "ContractSummary":
            return {
                "parties": ["Beta LLC", "Alex Studio"],
                "effective_date": "January 1, 2027",
                "term": "Ongoing",
                "payment_terms": "$4,000 due Net 30",
                "key_obligations": ["Deliver consulting services"],
                "termination": "Immediate termination without notice",
            }
        return {
            "flags": [
                {
                    "clause_text": "Consultant accepts unlimited liability",
                    "category": "Unlimited Liability",
                    "severity": "High",
                    "reason": "Uncapped financial exposure.",
                    "safer_alternative": "Cap liability at total fees paid.",
                }
            ]
        }

    monkeypatch.setattr(agent, "_call_gemini_json", fake_gemini_json)
    monkeypatch.setattr(
        agent,
        "_call_gemini_text",
        lambda prompt: "Subject: Proposed Revisions to Services Agreement\n\nHi Beta LLC team,\nPlease cap liability.",
    )

    # Summarise
    sum_res = agent.summarise_contract("c-agent-1")
    assert sum_res["summary"]["parties"] == ["Beta LLC", "Alex Studio"]
    assert sum_res["disclaimer"] == AI_DISCLAIMER

    # Flag risky clauses (merges LLM + rule check for Termination Without Notice)
    risk_res = agent.flag_risky_clauses("c-agent-1")
    assert risk_res["overall_risk"] == "High"
    categories = {f["category"] for f in risk_res["flags"]}
    assert "Unlimited Liability" in categories
    assert "Termination Without Notice" in categories
    assert risk_res["disclaimer"] == AI_DISCLAIMER

    # Case notes tools
    note_res = agent.save_case_note("c-agent-1", "Client agreed to discuss liability cap.")
    assert note_res["note"]["contract_id"] == "c-agent-1"
    search_res = agent.search_case_notes("liability cap")
    assert search_res["count"] == 1

    # Draft negotiation email
    email_res = agent.draft_negotiation_email("c-agent-1")
    assert "Proposed Revisions" in email_res["email"]
    assert AI_DISCLAIMER in email_res["email"]

    # Verify persistence
    saved = storage.get_contract("c-agent-1")
    assert saved is not None
    assert saved.status == "analysed"
    assert saved.summary is not None
    assert saved.risk_report is not None
    assert saved.negotiation_email is not None


def test_root_adk_agent_definition_and_chat(tmp_path, monkeypatch):
    _seed_docx_contract(
        tmp_path,
        monkeypatch,
        ["This agreement allows termination with 30 days written notice."],
    )
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-for-unit-test")

    root = agent.build_root_agent()
    assert root.name == "clauseguard_root_agent"
    assert len(root.tools) == 6

    class FakeRunner:
        def __init__(self, **kwargs):
            pass

        async def run_async(self, **kwargs):
            yield SimpleNamespace(
                is_final_response=lambda: True,
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text="You must provide 30 days written notice before terminating.")]
                ),
            )

    monkeypatch.setattr(agent, "Runner", FakeRunner)

    reply, sid = asyncio.run(
        agent.chat_with_agent("c-agent-1", "What happens if I terminate early?")
    )
    assert "30 days written notice" in reply
    assert AI_DISCLAIMER in reply
    assert sid.startswith("session-c-agent-1-")


def _make_minimal_pdf_bytes(text: str | None) -> bytes:
    """Build a valid single-page PDF in memory with optional text content."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    if text:
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_extract_pdf_text_and_scanned_empty_pdf():
    pdf_bytes = _make_minimal_pdf_bytes("Consulting Agreement between Acme Ltd and Jane Doe.")
    extracted = agent.extract_text_from_bytes("agreement.pdf", "application/pdf", pdf_bytes)
    assert "Consulting Agreement" in extracted

    blank_pdf = _make_minimal_pdf_bytes(None)
    with pytest.raises(agent.EmptyContractTextError):
        agent.extract_text_from_bytes("scanned.pdf", "application/pdf", blank_pdf)


def test_gemini_retry_and_fallback_on_503(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "gemini-flash-lite-latest")
    monkeypatch.setattr(agent.time, "sleep", lambda _s: None)

    calls: list[str] = []

    class FakeModels:
        def generate_content(self, model, contents, config):
            calls.append(model)
            if model == "gemini-3.8-flash":
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return SimpleNamespace(text='{"parties": ["Acme"], "effective_date": "Today", "term": "1 year", "payment_terms": "Net 30", "key_obligations": [], "termination": "30 days"}')

    monkeypatch.setattr(agent, "_get_genai_client", lambda: SimpleNamespace(models=FakeModels()))

    result = agent._call_gemini_json("Summarise this", agent.ContractSummary)
    assert result["parties"] == ["Acme"]
    assert calls == ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-flash-lite-latest"]
