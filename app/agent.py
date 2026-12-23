"""Google ADK agent, deterministic + LLM risk checks, and contract analysis tools."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import docx
from google import genai
from google.adk.agents import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field
from pypdf import PdfReader

from app import storage
from app.models import (
    AI_DISCLAIMER,
    ContractRecord,
    ContractSummary,
    OverallRisk,
    RiskFlag,
    RiskReport,
    Severity,
)

logger = logging.getLogger("clauseguard.agent")

APP_NAME = "clauseguard"
MAX_CONTRACT_CHARS_FOR_PROMPT = 60_000


class ContractNotFoundError(Exception):
    """Raised when a requested contract does not exist."""


class EmptyContractTextError(Exception):
    """Raised when no readable text can be extracted from a contract file."""


class MissingApiKeyError(Exception):
    """Raised when GEMINI_API_KEY is missing for an LLM call."""


class AgentExecutionError(Exception):
    """Raised when Gemini or the ADK agent fails to produce a valid result."""


class _RiskFlagsPayload(BaseModel):
    """Structured schema expected from Gemini risk review."""

    flags: list[RiskFlag] = Field(default_factory=list)


@dataclass(frozen=True)
class RiskRule:
    """Deterministic keyword/regex rule for one checklist category."""

    category: str
    severity: Severity
    patterns: tuple[re.Pattern[str], ...]
    reason: str
    safer_alternative: str


# Checklist from specification:
# unlimited liability, one-sided indemnity, auto-renewal, termination without notice,
# non-compete, IP assignment, unfavourable jurisdiction, late-payment penalties,
# unilateral changes.
RISK_RULES: tuple[RiskRule, ...] = (
    RiskRule(
        category="Unlimited Liability",
        severity="High",
        patterns=(
            re.compile(r"\bunlimited\s+liability\b", re.IGNORECASE),
            re.compile(r"\bwithout\s+(any\s+)?(cap|limit(ation)?)\s+on\s+liability\b", re.IGNORECASE),
            re.compile(r"\bliab(le|ility)\s+for\s+all\s+(damages|losses)\b", re.IGNORECASE),
            re.compile(r"\bno\s+cap\s+on\s+(damages|liability)\b", re.IGNORECASE),
        ),
        reason="Exposes you to uncapped financial damages far exceeding the contract value.",
        safer_alternative="Cap total aggregate liability at the fees paid under the contract in the preceding 12 months, excluding mutual confidentiality or fraud.",
    ),
    RiskRule(
        category="One-Sided Indemnity",
        severity="High",
        patterns=(
            re.compile(r"\b(contractor|freelancer|vendor|provider|consultant)\s+shall\s+indemnify\b", re.IGNORECASE),
            re.compile(r"\bindemnify,?\s+defend,?\s+and\s+hold\s+harmless\b", re.IGNORECASE),
            re.compile(r"\bsolely\s+indemnify\b", re.IGNORECASE),
        ),
        reason="Places one-sided indemnification obligations on you without reciprocal protection from the other party.",
        safer_alternative="Make indemnification mutual, limited to third-party claims arising directly from each party's gross negligence, wilful misconduct, or IP infringement.",
    ),
    RiskRule(
        category="Auto-Renewal",
        severity="Medium",
        patterns=(
            re.compile(r"\bauto(?:matically)?[\s-]+renew(?:s|ed|al)?\b", re.IGNORECASE),
            re.compile(r"\bevergreen\b", re.IGNORECASE),
            re.compile(r"\bsuccessive\s+(?:one|1|annual|year)[\s-]+year\s+terms?\b", re.IGNORECASE),
        ),
        reason="Locks you into another contract cycle unless cancelled within a narrow notice window.",
        safer_alternative="Require written mutual consent to renew, or send a reminder notice at least 30 days before renewal with an easy opt-out.",
    ),
    RiskRule(
        category="Termination Without Notice",
        severity="High",
        patterns=(
            re.compile(r"\bterminat(?:e|ed|ing|ion)\s+(?:immediately\s+)?without\s+(?:prior\s+)?(?:written\s+)?notice\b", re.IGNORECASE),
            re.compile(r"\bterminat(?:e|ed)\s+at\s+any\s+time\s+for\s+any\s+reason\s+without\s+(?:prior\s+)?(?:written\s+)?notice\b", re.IGNORECASE),
            re.compile(r"\bimmediate\s+termination\s+for\s+convenience\b", re.IGNORECASE),
        ),
        reason="Allows abrupt termination without notice or transition time, putting expected revenue at risk.",
        safer_alternative="Require at least 14 to 30 days' written notice for termination for convenience, plus full payment for work completed and non-cancellable commitments.",
    ),
    RiskRule(
        category="Non-Compete",
        severity="High",
        patterns=(
            re.compile(r"\bnon[\s-]?compet(?:e|ition)\b", re.IGNORECASE),
            re.compile(r"\brestrictive\s+covenant\b", re.IGNORECASE),
            re.compile(r"\bshall\s+not\s+(?:work|provide\s+services|engage)\s+(?:for|with)\s+(?:any\s+)?competitor\b", re.IGNORECASE),
        ),
        reason="Restricts your ability to take on other clients or earn a living after or during the engagement.",
        safer_alternative="Remove the non-compete entirely and rely on confidentiality and narrow non-solicitation clauses instead.",
    ),
    RiskRule(
        category="IP Assignment",
        severity="Medium",
        patterns=(
            re.compile(r"\bwork\s+(?:made\s+)?for\s+hire\b", re.IGNORECASE),
            re.compile(r"\bassign(?:s|ed|ment)?\s+all\s+(?:right,?\s+title,?\s+and\s+interest|intellectual\s+property)\b", re.IGNORECASE),
            re.compile(r"\ball\s+intellectual\s+property\s+(?:rights\s+)?(?:shall\s+)?belong\s+(?:exclusively\s+)?to\s+(?:client|company)\b", re.IGNORECASE),
            re.compile(r"\bpre-?existing\s+(?:ip|intellectual\s+property)\b", re.IGNORECASE),
        ),
        reason="May transfer ownership of your pre-existing tools, libraries, or unpaid work before full payment is received.",
        safer_alternative="Carve out your pre-existing IP and generic know-how, and make final deliverable IP assignment contingent upon receipt of full payment.",
    ),
    RiskRule(
        category="Unfavourable Jurisdiction",
        severity="Medium",
        patterns=(
            re.compile(r"\bexclusive\s+jurisdiction\b", re.IGNORECASE),
            re.compile(r"\bgoverned\s+by\s+the\s+laws\s+of\b", re.IGNORECASE),
            re.compile(r"\bmandatory\s+(?:binding\s+)?arbitration\b", re.IGNORECASE),
            re.compile(r"\bwaiv(?:e|er)\s+(?:any\s+)?objection\s+to\s+venue\b", re.IGNORECASE),
        ),
        reason="Could force you to litigate or arbitrate disputes in a distant or costly foreign venue.",
        safer_alternative="Select a neutral or mutually convenient jurisdiction and allow remote/video proceedings or small-claims court.",
    ),
    RiskRule(
        category="Late-Payment Penalties",
        severity="Medium",
        patterns=(
            re.compile(r"\blate[\s-]+payment\s+(?:fee|penalt(?:y|ies)|interest)\b", re.IGNORECASE),
            re.compile(r"\b(?:interest|penalty)\s+of\s+\d+(?:\.\d+)?%\s+per\s+(?:month|week|day)\b", re.IGNORECASE),
            re.compile(r"\bforfeit\s+(?:all\s+)?(?:unpaid\s+)?fees\b", re.IGNORECASE),
            re.compile(r"\bpay\s+when\s+paid\b", re.IGNORECASE),
        ),
        reason="Contains asymmetric penalty rates, fee forfeiture, or payment conditions tied to third parties.",
        safer_alternative="Set clear Net-15 or Net-30 payment terms, remove fee forfeiture or pay-when-paid language, and allow suspension of work if invoices are overdue.",
    ),
    RiskRule(
        category="Unilateral Changes",
        severity="High",
        patterns=(
            re.compile(r"\bmodif(?:y|ies|ication)\s+(?:this\s+agreement|these\s+terms)\s+at\s+any\s+time\b", re.IGNORECASE),
            re.compile(r"\bunilateral(?:ly)?\s+(?:amend|change|modify|update)\b", re.IGNORECASE),
            re.compile(r"\bsole\s+discretion\s+to\s+(?:amend|change|modify|revise)\b", re.IGNORECASE),
            re.compile(r"\bposted\s+on\s+(?:our\s+)?website\s+without\s+notice\b", re.IGNORECASE),
        ),
        reason="Lets the counterparty alter pricing, scope, or legal obligations without your agreement.",
        safer_alternative="Require any amendment or scope change to be in writing and signed by both parties.",
    ),
)

_SESSION_SERVICE = InMemorySessionService()


def get_gemini_model() -> str:
    """Return Gemini model name from GEMINI_MODEL env var."""
    return os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"


def get_gemini_fallback_models() -> list[str]:
    """Return ordered list of Gemini models to try if the primary model is unavailable."""
    primary = get_gemini_model()
    raw = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-flash-lite-latest")
    models = [primary]
    for item in raw.split(","):
        candidate = item.strip()
        if candidate and candidate not in models:
            models.append(candidate)
    return models


def _is_transient_gemini_error(exc: Exception) -> bool:
    """Return True when Gemini returns a temporary overload, rate-limit, or 5xx error."""
    text = str(exc).lower()
    markers = (
        "503",
        "unavailable",
        "high demand",
        "overloaded",
        "429",
        "resource_exhausted",
        "500",
        "internal",
    )
    return any(marker in text for marker in markers)


def get_gemini_api_key() -> str:
    """Return Gemini API key from GEMINI_API_KEY (or GOOGLE_API_KEY fallback)."""
    key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
    if not key:
        raise MissingApiKeyError(
            "GEMINI_API_KEY environment variable is not set. Add it to your environment before calling AI features."
        )
    # Keep GOOGLE_API_KEY synced for google-adk's underlying client lookup.
    os.environ.setdefault("GOOGLE_API_KEY", key)
    return key


def _get_genai_client() -> genai.Client:
    """Instantiate a Gemini client using the configured API key."""
    return genai.Client(api_key=get_gemini_api_key())


def _extract_pdf_text(data: bytes) -> str:
    """Extract text from PDF bytes using pypdf."""
    reader = PdfReader(io.BytesIO(data))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    return "\n\n".join(p for p in pages if p).strip()


def _extract_docx_text(data: bytes) -> str:
    """Extract paragraph and table text from DOCX bytes using python-docx."""
    document = docx.Document(io.BytesIO(data))
    parts: list[str] = []
    for para in document.paragraphs:
        text = para.text.strip()
        if text:
            parts.append(text)
    for table in document.tables:
        for row in table.rows:
            row_cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if row_cells:
                parts.append(" | ".join(row_cells))
    return "\n".join(parts).strip()


def extract_text_from_bytes(filename: str, content_type: str, data: bytes) -> str:
    """Extract plain text from uploaded PDF or DOCX bytes."""
    lower = filename.lower()
    if lower.endswith(".pdf") or content_type == "application/pdf":
        text = _extract_pdf_text(data)
    elif lower.endswith(".docx") or content_type in {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }:
        text = _extract_docx_text(data)
    else:
        raise ValueError(f"Unsupported file format for {filename!r}. Only PDF and DOCX are supported.")

    if not text or len(text.strip()) < 10:
        raise EmptyContractTextError(
            "Could not extract readable text from this file. If this is a scanned PDF, please upload a text-based PDF or DOCX."
        )
    return text


def _split_clauses(text: str) -> list[str]:
    """Split contract text into sentence-like chunks for rule matching."""
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return []
    chunks = re.split(r"(?<=[.;])\s+|\n+", normalized)
    return [c.strip() for c in chunks if len(c.strip()) >= 12]


def run_rule_checks(text: str) -> list[RiskFlag]:
    """Run deterministic keyword/regex checks across the 9 risk categories."""
    clauses = _split_clauses(text)
    found: list[RiskFlag] = []
    seen_pairs: set[tuple[str, str]] = set()

    for clause in clauses:
        for rule in RISK_RULES:
            if any(pattern.search(clause) for pattern in rule.patterns):
                snippet = clause[:400].strip()
                key = (rule.category.lower(), snippet[:80].lower())
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                found.append(
                    RiskFlag(
                        clause_text=snippet,
                        category=rule.category,
                        severity=rule.severity,
                        reason=rule.reason,
                        safer_alternative=rule.safer_alternative,
                    )
                )
    return found


def _parse_json_response(raw_text: str) -> Any:
    """Parse JSON from an LLM response, stripping optional markdown fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _generate_with_retry(
    client: genai.Client,
    contents: str,
    config: types.GenerateContentConfig,
):
    """Call Gemini with short retry + fallback model when hitting temporary 503/429 spikes."""
    models = get_gemini_fallback_models()
    last_exc: Optional[Exception] = None

    for model_name in models:
        for attempt in range(2):
            try:
                return client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                last_exc = exc
                if not _is_transient_gemini_error(exc):
                    raise
                logger.warning(
                    "Transient Gemini error on model=%s attempt=%d: %s",
                    model_name,
                    attempt + 1,
                    type(exc).__name__,
                )
                if attempt == 0:
                    time.sleep(1.5)
        # Continue to the next fallback model after transient failures on this model.

    raise last_exc if last_exc is not None else AgentExecutionError("AI model call failed.")


def _call_gemini_json(prompt: str, schema: type[BaseModel]) -> dict[str, Any]:
    """Call Gemini and parse structured JSON conforming to a Pydantic schema."""
    client = _get_genai_client()
    try:
        response = _generate_with_retry(
            client=client,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        raw = response.text or ""
        return _parse_json_response(raw)
    except MissingApiKeyError:
        raise
    except Exception as exc:
        logger.error("Gemini JSON call failed: %s", type(exc).__name__)
        raise AgentExecutionError(f"AI analysis failed: {exc}") from exc


def _call_gemini_text(prompt: str) -> str:
    """Call Gemini and return plain text output."""
    client = _get_genai_client()
    try:
        response = _generate_with_retry(
            client=client,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.3),
        )
        text = (response.text or "").strip()
        if not text:
            raise AgentExecutionError("AI model returned an empty response.")
        return text
    except MissingApiKeyError:
        raise
    except Exception as exc:
        logger.error("Gemini text call failed: %s", type(exc).__name__)
        raise AgentExecutionError(f"AI generation failed: {exc}") from exc


def _require_contract(contract_id: str) -> ContractRecord:
    """Fetch a contract or raise ContractNotFoundError."""
    contract = storage.get_contract(contract_id)
    if contract is None:
        raise ContractNotFoundError(f"Contract '{contract_id}' not found.")
    return contract


def _ensure_extracted_text(contract_id: str) -> tuple[ContractRecord, str]:
    """Return the contract record and extracted text, extracting from storage if needed."""
    contract = _require_contract(contract_id)
    if contract.extracted_text and contract.extracted_text.strip():
        return contract, contract.extracted_text

    raw_bytes = storage.download_contract_file(contract.s3_key)
    text = extract_text_from_bytes(contract.filename, contract.content_type, raw_bytes)
    updated = contract.model_copy(update={"extracted_text": text})
    storage.save_contract(updated)
    return updated, text


def _compute_overall_risk(flags: list[RiskFlag]) -> OverallRisk:
    """Determine overall contract risk severity from flagged clauses."""
    severities = {flag.severity for flag in flags}
    if "High" in severities:
        return "High"
    if "Medium" in severities:
        return "Medium"
    return "Low"


def _merge_risk_flags(rule_flags: list[RiskFlag], llm_flags: list[RiskFlag]) -> list[RiskFlag]:
    """Combine LLM-reviewed flags with deterministic rule hits without duplicates."""
    merged: list[RiskFlag] = list(llm_flags)
    existing_keys = {
        (f.category.strip().lower(), f.clause_text[:60].strip().lower())
        for f in merged
    }
    for rule_flag in rule_flags:
        # Avoid duplicating if LLM already flagged the same category with overlapping snippet.
        overlaps = any(
            existing.category.strip().lower() == rule_flag.category.strip().lower()
            and (
                rule_flag.clause_text[:40].lower() in existing.clause_text.lower()
                or existing.clause_text[:40].lower() in rule_flag.clause_text.lower()
            )
            for existing in merged
        )
        key = (rule_flag.category.strip().lower(), rule_flag.clause_text[:60].strip().lower())
        if not overlaps and key not in existing_keys:
            merged.append(rule_flag)
            existing_keys.add(key)

    severity_rank = {"High": 0, "Medium": 1, "Low": 2}
    merged.sort(key=lambda flag: severity_rank.get(flag.severity, 3))
    return merged


def _ensure_disclaimer(text: str) -> str:
    """Ensure every AI text output includes the required legal disclaimer."""
    if AI_DISCLAIMER.lower() in text.lower():
        return text
    return f"{text.rstrip()}\n\n---\n{AI_DISCLAIMER}"


# ---------------------------------------------------------------------------
# Root ADK Agent Tools
# ---------------------------------------------------------------------------


def extract_contract_text(contract_id: str) -> dict[str, Any]:
    """Read the contract file from storage (S3 or local) and extract its plain text.

    Args:
        contract_id: Unique identifier of the uploaded contract.
    """
    _, text = _ensure_extracted_text(contract_id)
    return {
        "contract_id": contract_id,
        "character_count": len(text),
        "text_preview": text[:2000],
        "disclaimer": AI_DISCLAIMER,
    }


def summarise_contract(contract_id: str) -> dict[str, Any]:
    """Generate a structured summary of a contract and persist it to storage.

    Extracts parties, effective date, term, payment terms, key obligations, and
    termination terms.
    """
    contract, text = _ensure_extracted_text(contract_id)
    prompt = (
        "You are an expert contract analyst assisting freelancers and small businesses.\n"
        "Extract a clear, factual structured summary from the contract below.\n"
        "If a field is not stated in the contract, write 'Not specified'.\n\n"
        f"CONTRACT TEXT:\n{text[:MAX_CONTRACT_CHARS_FOR_PROMPT]}"
    )
    raw_summary = _call_gemini_json(prompt, ContractSummary)
    summary = ContractSummary.model_validate(raw_summary)

    updated = contract.model_copy(update={"summary": summary})
    storage.save_contract(updated)
    return {
        "contract_id": contract_id,
        "summary": summary.model_dump(mode="json"),
        "disclaimer": AI_DISCLAIMER,
    }


def flag_risky_clauses(contract_id: str) -> dict[str, Any]:
    """Analyse a contract using deterministic rules plus Gemini review and save the risk report.

    Checks for: unlimited liability, one-sided indemnity, auto-renewal,
    termination without notice, non-compete, IP assignment, unfavourable
    jurisdiction, late-payment penalties, and unilateral changes.
    """
    contract, text = _ensure_extracted_text(contract_id)
    rule_flags = run_rule_checks(text)
    rule_hints_json = json.dumps([f.model_dump(mode="json") for f in rule_flags], indent=2)

    prompt = (
        "You are a contract risk reviewer protecting freelancers and small businesses.\n"
        "Review the contract text below and inspect all 9 checklist areas:\n"
        "1. Unlimited Liability\n"
        "2. One-Sided Indemnity\n"
        "3. Auto-Renewal\n"
        "4. Termination Without Notice\n"
        "5. Non-Compete\n"
        "6. IP Assignment\n"
        "7. Unfavourable Jurisdiction\n"
        "8. Late-Payment Penalties\n"
        "9. Unilateral Changes\n\n"
        "For each genuine risk present in the contract, return: clause_text (exact quote), "
        "category, severity ('High', 'Medium', or 'Low'), reason (plain English impact), "
        "and safer_alternative (concrete suggested replacement language).\n"
        "Do NOT invent clauses that are not in the contract.\n\n"
        f"PRELIMINARY RULE MATCHES:\n{rule_hints_json}\n\n"
        f"CONTRACT TEXT:\n{text[:MAX_CONTRACT_CHARS_FOR_PROMPT]}"
    )
    raw_payload = _call_gemini_json(prompt, _RiskFlagsPayload)
    parsed_payload = _RiskFlagsPayload.model_validate(raw_payload)
    merged_flags = _merge_risk_flags(rule_flags, parsed_payload.flags)
    overall_risk = _compute_overall_risk(merged_flags)

    report = RiskReport(
        contract_id=contract_id,
        overall_risk=overall_risk,
        flags=merged_flags,
        generated_at=datetime.now(timezone.utc).isoformat(),
        disclaimer=AI_DISCLAIMER,
    )

    # Reload latest record in case summary was saved concurrently.
    latest = _require_contract(contract_id)
    updated = latest.model_copy(
        update={
            "risk_report": report,
            "overall_risk": overall_risk,
            "status": "analysed",
        }
    )
    storage.save_contract(updated)
    return report.model_dump(mode="json")


def save_case_note(contract_id: str, note: str) -> dict[str, Any]:
    """Save a case note linked to a contract in DynamoDB/local storage."""
    _require_contract(contract_id)
    if not note or not note.strip():
        raise ValueError("Note content cannot be empty.")
    created = storage.create_note(contract_id, note)
    return {
        "note": created.model_dump(mode="json"),
        "disclaimer": AI_DISCLAIMER,
    }


def search_case_notes(query: str) -> dict[str, Any]:
    """Search across saved case notes by keyword."""
    matches = storage.search_notes(query)
    return {
        "query": query,
        "count": len(matches),
        "notes": [n.model_dump(mode="json") for n in matches],
        "disclaimer": AI_DISCLAIMER,
    }


def draft_negotiation_email(contract_id: str) -> dict[str, Any]:
    """Draft a professional negotiation email based on the contract's flagged clauses."""
    contract, text = _ensure_extracted_text(contract_id)

    if contract.summary is None:
        summarise_contract(contract_id)
        contract = _require_contract(contract_id)

    if contract.risk_report is None:
        flag_risky_clauses(contract_id)
        contract = _require_contract(contract_id)

    flags = contract.risk_report.flags if contract.risk_report else []
    summary_json = (
        json.dumps(contract.summary.model_dump(mode="json"), indent=2)
        if contract.summary
        else "{}"
    )
    flags_json = json.dumps([f.model_dump(mode="json") for f in flags], indent=2)

    prompt = (
        "Draft a polite, constructive, business-friendly contract negotiation email "
        "on behalf of a freelancer or small business owner.\n"
        "Include a clear Subject line, brief opening thanking the counterparty, "
        "bulleted requested revisions referencing the flagged clauses and safer alternatives, "
        "and a collaborative closing.\n"
        "If no risky clauses were flagged, draft a brief confirmation email noting readiness to proceed.\n\n"
        f"FILENAME: {contract.filename}\n"
        f"SUMMARY:\n{summary_json}\n\n"
        f"FLAGGED RISKS:\n{flags_json}\n\n"
        f"CONTRACT EXCERPT:\n{text[:15_000]}"
    )
    email_text = _ensure_disclaimer(_call_gemini_text(prompt))

    latest = _require_contract(contract_id)
    storage.save_contract(latest.model_copy(update={"negotiation_email": email_text}))
    return {
        "contract_id": contract_id,
        "email": email_text,
        "disclaimer": AI_DISCLAIMER,
    }


# ---------------------------------------------------------------------------
# Root Google ADK Agent & Chat Runner
# ---------------------------------------------------------------------------


def build_root_agent(model_name: Optional[str] = None) -> Agent:
    """Create the ClauseGuard root ADK agent wired with contract tools."""
    return Agent(
        name="clauseguard_root_agent",
        model=model_name or get_gemini_model(),
        description=(
            "ClauseGuard AI contract helper that extracts contract text, summarises terms, "
            "flags risky clauses, manages case notes, drafts negotiation emails, and answers "
            "user questions about uploaded contracts."
        ),
        instruction=(
            "You are ClauseGuard, an AI contract assistant for freelancers and small businesses.\n"
            "Always use your tools to inspect the contract text, summary, risk flags, and case notes "
            "before answering questions about a contract.\n"
            "Never fabricate contract clauses or legal facts. Explain obligations and risks in clear, "
            "plain English. Every response must end with the exact line: 'AI assistance, not legal advice.'"
        ),
        tools=[
            extract_contract_text,
            summarise_contract,
            flag_risky_clauses,
            save_case_note,
            search_case_notes,
            draft_negotiation_email,
        ],
    )


async def chat_with_agent(
    contract_id: str,
    message: str,
    session_id: Optional[str] = None,
) -> tuple[str, str]:
    """Run an ADK conversation turn for a specific contract and return (reply, session_id)."""
    contract, text = _ensure_extracted_text(contract_id)
    get_gemini_api_key()

    active_session_id = session_id or f"session-{contract_id}-{uuid.uuid4().hex[:8]}"
    user_id = "clauseguard-user"

    existing_session = await _SESSION_SERVICE.get_session(
        app_name=APP_NAME,
        user_id=user_id,
        session_id=active_session_id,
    )
    if existing_session is None:
        await _SESSION_SERVICE.create_session(
            app_name=APP_NAME,
            user_id=user_id,
            session_id=active_session_id,
        )

    context_prefix = (
        f"[Active Contract ID: {contract.contract_id} | Filename: {contract.filename} | "
        f"Status: {contract.status} | Overall Risk: {contract.overall_risk}]\n"
        f"Contract Excerpt (first 8000 chars):\n{text[:8000]}\n\n"
        f"User Question: {message.strip()}"
    )
    user_content = types.Content(
        role="user",
        parts=[types.Part.from_text(text=context_prefix)],
    )

    reply_chunks: list[str] = []
    last_exc: Optional[Exception] = None
    for model_name in get_gemini_fallback_models():
        reply_chunks = []
        runner = Runner(
            agent=build_root_agent(model_name=model_name),
            app_name=APP_NAME,
            session_service=_SESSION_SERVICE,
        )
        try:
            async for event in runner.run_async(
                user_id=user_id,
                session_id=active_session_id,
                new_message=user_content,
            ):
                if event.is_final_response() and event.content and event.content.parts:
                    for part in event.content.parts:
                        if getattr(part, "text", None):
                            reply_chunks.append(part.text)
            if reply_chunks:
                break
        except Exception as exc:
            last_exc = exc
            if _is_transient_gemini_error(exc):
                logger.warning("Transient ADK chat error on model=%s: %s", model_name, type(exc).__name__)
                continue
            logger.error("ADK chat execution failed: %s", type(exc).__name__)
            raise AgentExecutionError(f"Agent chat failed: {exc}") from exc

    final_reply = "\n".join(reply_chunks).strip()
    if not final_reply:
        if last_exc is not None:
            logger.error("ADK chat failed on all models: %s", type(last_exc).__name__)
            raise AgentExecutionError(f"Agent chat failed: {last_exc}") from last_exc
        raise AgentExecutionError("The agent did not return a response.")

    return _ensure_disclaimer(final_reply), active_session_id
