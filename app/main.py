"""FastAPI application and REST API endpoints for ClauseGuard."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import agent, storage
from app.models import (
    AI_DISCLAIMER,
    AnalysisResponse,
    CaseNote,
    ChatRequest,
    ChatResponse,
    ContractListItem,
    ContractRecord,
    EmailResponse,
    NoteCreateRequest,
    NoteUpdateRequest,
)

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger("clauseguard.api")

MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = {".pdf", ".docx"}
ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/octet-stream",  # Some browsers/clients send generic binary MIME for .docx/.pdf
}

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="ClauseGuard",
    description="AI Contract Helper for Freelancers and Small Businesses",
    version="1.0.0",
)

api_router = APIRouter(prefix="/api")


def _health_payload() -> dict[str, str]:
    """Return service health metadata without exposing secrets."""
    return {
        "status": "ok",
        "service": "clauseguard",
        "storage_backend": storage.get_storage_backend(),
    }


@app.get("/health", tags=["health"])
def root_health() -> dict[str, str]:
    """Health check endpoint at /health for Docker and EC2 verification."""
    return _health_payload()


@api_router.get("/health", tags=["health"])
def api_health() -> dict[str, str]:
    """Health check endpoint under /api/health."""
    return _health_payload()


def _validate_upload(file: UploadFile, data: bytes) -> tuple[str, str]:
    """Validate file extension, MIME type, and size constraints."""
    raw_name = file.filename or ""
    ext = Path(raw_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Please upload a .pdf or .docx contract.",
        )

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type and content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid file content type. Only PDF and DOCX files are accepted.",
        )

    if len(data) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    if len(data) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="File size exceeds the 10 MB limit.",
        )

    resolved_type = (
        "application/pdf"
        if ext == ".pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return storage.sanitise_filename(raw_name), resolved_type


def _handle_agent_error(exc: Exception) -> HTTPException:
    """Map domain/agent errors to clear HTTP status codes and JSON messages."""
    if isinstance(exc, agent.ContractNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, agent.EmptyContractTextError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    if isinstance(exc, agent.MissingApiKeyError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@api_router.post(
    "/contracts",
    response_model=ContractRecord,
    status_code=status.HTTP_201_CREATED,
    tags=["contracts"],
)
async def upload_contract(file: UploadFile = File(...)) -> ContractRecord:
    """Upload a PDF or DOCX contract and store it in S3/local storage + DynamoDB."""
    # Read up to MAX_FILE_SIZE_BYTES + 1 to enforce limit safely without unbounded memory use.
    data = await file.read(MAX_FILE_SIZE_BYTES + 1)
    safe_filename, resolved_type = _validate_upload(file, data)

    contract_id = str(uuid.uuid4())
    s3_key = storage.upload_contract_file(contract_id, safe_filename, data, resolved_type)

    record = ContractRecord(
        contract_id=contract_id,
        filename=safe_filename,
        content_type=resolved_type,
        file_size=len(data),
        s3_key=s3_key,
        uploaded_at=datetime.now(timezone.utc).isoformat(),
        status="uploaded",
        overall_risk="Not analysed",
        disclaimer=AI_DISCLAIMER,
    )
    storage.save_contract(record)
    logger.info("Uploaded contract_id=%s size=%d", contract_id, len(data))
    return record


@api_router.get("/contracts", response_model=list[ContractListItem], tags=["contracts"])
def list_contracts() -> list[ContractListItem]:
    """List all uploaded contracts with risk status."""
    records = storage.list_contracts()
    return [
        ContractListItem(
            contract_id=r.contract_id,
            filename=r.filename,
            content_type=r.content_type,
            file_size=r.file_size,
            uploaded_at=r.uploaded_at,
            status=r.status,
            overall_risk=r.overall_risk,
        )
        for r in records
    ]


@api_router.get("/contracts/{contract_id}", response_model=ContractRecord, tags=["contracts"])
def get_contract(contract_id: str) -> ContractRecord:
    """Return full details, summary, risk report, and drafted email for a contract."""
    record = storage.get_contract(contract_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract '{contract_id}' not found.",
        )
    return record


@api_router.delete("/contracts/{contract_id}", tags=["contracts"])
def delete_contract(contract_id: str) -> dict[str, object]:
    """Delete a contract, its uploaded file, and its case notes."""
    deleted = storage.delete_contract(contract_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract '{contract_id}' not found.",
        )
    logger.info("Deleted contract_id=%s", contract_id)
    return {"deleted": True, "contract_id": contract_id}


@api_router.post(
    "/contracts/{contract_id}/analyse",
    response_model=AnalysisResponse,
    tags=["analysis"],
)
def analyse_contract(contract_id: str) -> AnalysisResponse:
    """Extract text, generate a structured summary, and flag risky clauses."""
    try:
        agent.extract_contract_text(contract_id)
        agent.summarise_contract(contract_id)
        agent.flag_risky_clauses(contract_id)
        updated = storage.get_contract(contract_id)
        if updated is None or updated.summary is None or updated.risk_report is None:
            raise agent.AgentExecutionError("Analysis did not persist expected outputs.")
        return AnalysisResponse(
            contract_id=contract_id,
            summary=updated.summary,
            risk_report=updated.risk_report,
            disclaimer=AI_DISCLAIMER,
        )
    except HTTPException:
        raise
    except (
        agent.ContractNotFoundError,
        agent.EmptyContractTextError,
        agent.MissingApiKeyError,
        agent.AgentExecutionError,
        ValueError,
    ) as exc:
        raise _handle_agent_error(exc) from exc
    except Exception as exc:
        logger.error("Unexpected error analysing contract_id=%s: %s", contract_id, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Could not process contract file: {exc}",
        ) from exc


@api_router.post(
    "/contracts/{contract_id}/email",
    response_model=EmailResponse,
    tags=["analysis"],
)
def generate_negotiation_email(contract_id: str) -> EmailResponse:
    """Draft a negotiation email addressing the contract's flagged risks."""
    try:
        result = agent.draft_negotiation_email(contract_id)
        return EmailResponse(
            contract_id=contract_id,
            email=result["email"],
            disclaimer=AI_DISCLAIMER,
        )
    except (
        agent.ContractNotFoundError,
        agent.EmptyContractTextError,
        agent.MissingApiKeyError,
        agent.AgentExecutionError,
        ValueError,
    ) as exc:
        raise _handle_agent_error(exc) from exc


@api_router.get("/contracts/{contract_id}/notes", response_model=list[CaseNote], tags=["notes"])
def list_contract_notes(contract_id: str) -> list[CaseNote]:
    """List case notes attached to a contract."""
    if storage.get_contract(contract_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract '{contract_id}' not found.",
        )
    return storage.list_notes(contract_id)


@api_router.post(
    "/contracts/{contract_id}/notes",
    response_model=CaseNote,
    status_code=status.HTTP_201_CREATED,
    tags=["notes"],
)
def create_contract_note(contract_id: str, payload: NoteCreateRequest) -> CaseNote:
    """Create a case note for a contract."""
    if storage.get_contract(contract_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contract '{contract_id}' not found.",
        )
    if not payload.content.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Note content cannot be empty.",
        )
    return storage.create_note(contract_id, payload.content)


@api_router.put(
    "/contracts/{contract_id}/notes/{note_id}",
    response_model=CaseNote,
    tags=["notes"],
)
def update_contract_note(
    contract_id: str,
    note_id: str,
    payload: NoteUpdateRequest,
) -> CaseNote:
    """Update an existing case note."""
    if not payload.content.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Note content cannot be empty.",
        )
    updated = storage.update_note(contract_id, note_id, payload.content)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Note '{note_id}' not found for contract '{contract_id}'.",
        )
    return updated


@api_router.delete("/contracts/{contract_id}/notes/{note_id}", tags=["notes"])
def delete_contract_note(contract_id: str, note_id: str) -> dict[str, object]:
    """Delete a case note."""
    deleted = storage.delete_note(contract_id, note_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Note '{note_id}' not found for contract '{contract_id}'.",
        )
    return {"deleted": True, "note_id": note_id}


@api_router.get("/notes/search", response_model=list[CaseNote], tags=["notes"])
def search_notes(q: str = Query(default="", max_length=200)) -> list[CaseNote]:
    """Search case notes across all contracts."""
    return storage.search_notes(q)


@api_router.post("/chat", response_model=ChatResponse, tags=["chat"])
async def chat(payload: ChatRequest) -> ChatResponse:
    """Ask the ClauseGuard ADK agent a question about a specific contract."""
    if not payload.message.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty.",
        )
    try:
        reply, session_id = await agent.chat_with_agent(
            contract_id=payload.contract_id,
            message=payload.message,
            session_id=payload.session_id,
        )
        return ChatResponse(
            contract_id=payload.contract_id,
            reply=reply,
            session_id=session_id,
            disclaimer=AI_DISCLAIMER,
        )
    except (
        agent.ContractNotFoundError,
        agent.EmptyContractTextError,
        agent.MissingApiKeyError,
        agent.AgentExecutionError,
        ValueError,
    ) as exc:
        raise _handle_agent_error(exc) from exc


app.include_router(api_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index():
    """Serve the frontend single-page app when static assets are present."""
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return JSONResponse(
        content={"message": "ClauseGuard API is running. Visit /docs for OpenAPI documentation."}
    )
