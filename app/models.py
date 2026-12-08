"""Pydantic data models for ClauseGuard contracts, risk reports, notes, and API payloads."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

AI_DISCLAIMER = "AI assistance, not legal advice."

Severity = Literal["High", "Medium", "Low"]
OverallRisk = Literal["High", "Medium", "Low", "Not analysed"]
ContractStatus = Literal["uploaded", "analysed"]


class ContractSummary(BaseModel):
    """Structured summary of key contractual terms."""

    parties: list[str] = Field(default_factory=list)
    effective_date: str = "Not specified"
    term: str = "Not specified"
    payment_terms: str = "Not specified"
    key_obligations: list[str] = Field(default_factory=list)
    termination: str = "Not specified"


class RiskFlag(BaseModel):
    """Single risky clause identified in a contract."""

    clause_text: str
    category: str
    severity: Severity
    reason: str
    safer_alternative: str


class RiskReport(BaseModel):
    """Risk assessment report for a contract."""

    contract_id: str
    overall_risk: OverallRisk
    flags: list[RiskFlag] = Field(default_factory=list)
    generated_at: str
    disclaimer: str = AI_DISCLAIMER


class ContractRecord(BaseModel):
    """Full stored record for an uploaded contract and its analysis outputs."""

    contract_id: str
    filename: str
    content_type: str
    file_size: int
    s3_key: str
    uploaded_at: str
    status: ContractStatus = "uploaded"
    overall_risk: OverallRisk = "Not analysed"
    extracted_text: Optional[str] = None
    summary: Optional[ContractSummary] = None
    risk_report: Optional[RiskReport] = None
    negotiation_email: Optional[str] = None
    disclaimer: str = AI_DISCLAIMER


class ContractListItem(BaseModel):
    """Lightweight contract summary for dashboard listings."""

    contract_id: str
    filename: str
    content_type: str
    file_size: int
    uploaded_at: str
    status: ContractStatus
    overall_risk: OverallRisk


class CaseNote(BaseModel):
    """User or agent case note attached to a contract."""

    note_id: str
    contract_id: str
    content: str
    created_at: str
    updated_at: str


class NoteCreateRequest(BaseModel):
    """Request body for creating a case note."""

    content: str = Field(..., min_length=1, max_length=5000)


class NoteUpdateRequest(BaseModel):
    """Request body for updating an existing case note."""

    content: str = Field(..., min_length=1, max_length=5000)


class AnalysisResponse(BaseModel):
    """Response returned after analysing a contract."""

    contract_id: str
    summary: ContractSummary
    risk_report: RiskReport
    disclaimer: str = AI_DISCLAIMER


class EmailResponse(BaseModel):
    """Response returned when generating a negotiation email."""

    contract_id: str
    email: str
    disclaimer: str = AI_DISCLAIMER


class ChatRequest(BaseModel):
    """Request body for chatting with the contract agent."""

    contract_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: Optional[str] = None


class ChatResponse(BaseModel):
    """Response returned by the contract chat endpoint."""

    contract_id: str
    reply: str
    session_id: str
    disclaimer: str = AI_DISCLAIMER
