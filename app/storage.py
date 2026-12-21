"""Storage layer for ClauseGuard supporting AWS (S3 + DynamoDB) and local development mode.

All AWS calls use boto3 with the default credential chain (IAM role on EC2, never
hard-coded keys). Set STORAGE_BACKEND=local for local filesystem + JSON storage.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from app.models import CaseNote, ContractRecord

_LOCAL_LOCK = threading.Lock()
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def get_storage_backend() -> str:
    """Return the active storage backend ('aws' or 'local')."""
    backend = os.getenv("STORAGE_BACKEND", "aws").strip().lower()
    if backend not in {"aws", "local"}:
        raise ValueError(f"Unsupported STORAGE_BACKEND: {backend!r}. Use 'aws' or 'local'.")
    return backend


def get_aws_region() -> str:
    """Return configured AWS region."""
    return os.getenv("AWS_REGION", "us-east-1").strip() or "us-east-1"


def get_s3_bucket() -> str:
    """Return configured S3 bucket name."""
    bucket = os.getenv("S3_BUCKET", "").strip()
    if not bucket:
        raise RuntimeError("S3_BUCKET environment variable is required when STORAGE_BACKEND=aws.")
    return bucket


def get_contracts_table_name() -> str:
    """Return configured DynamoDB contracts table name."""
    return os.getenv("DDB_CONTRACTS_TABLE", "clauseguard-contracts").strip() or "clauseguard-contracts"


def get_notes_table_name() -> str:
    """Return configured DynamoDB notes table name."""
    return os.getenv("DDB_NOTES_TABLE", "clauseguard-notes").strip() or "clauseguard-notes"


def get_local_storage_dir() -> Path:
    """Return base directory for local development storage."""
    return Path(os.getenv("LOCAL_STORAGE_DIR", ".local_data"))


def sanitise_filename(filename: str) -> str:
    """Sanitise an uploaded filename to prevent path traversal and unsafe characters."""
    base = Path(filename or "contract").name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        return "contract"
    return cleaned[:120]


def _s3_client():
    """Create an S3 client using the default boto3 credential chain."""
    return boto3.client("s3", region_name=get_aws_region())


def _dynamodb_resource():
    """Create a DynamoDB resource using the default boto3 credential chain."""
    return boto3.resource("dynamodb", region_name=get_aws_region())


def _ensure_local_dirs() -> tuple[Path, Path, Path]:
    """Ensure local storage directories and JSON stores exist."""
    base = get_local_storage_dir()
    files_dir = base / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    contracts_file = base / "contracts.json"
    notes_file = base / "notes.json"
    if not contracts_file.exists():
        contracts_file.write_text("{}", encoding="utf-8")
    if not notes_file.exists():
        notes_file.write_text("{}", encoding="utf-8")
    return files_dir, contracts_file, notes_file


def _read_json(path: Path) -> dict:
    """Read a JSON object from disk."""
    raw = path.read_text(encoding="utf-8").strip()
    return json.loads(raw) if raw else {}


def _write_json(path: Path, payload: dict) -> None:
    """Atomically write a JSON object to disk."""
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp_path.replace(path)


# ---------------------------------------------------------------------------
# Contract file operations (S3 or local files/)
# ---------------------------------------------------------------------------


def upload_contract_file(
    contract_id: str,
    filename: str,
    data: bytes,
    content_type: str,
) -> str:
    """Store raw contract file bytes and return its storage key."""
    safe_name = sanitise_filename(filename)
    s3_key = f"contracts/{contract_id}/{safe_name}"

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            files_dir, _, _ = _ensure_local_dirs()
            target = files_dir / s3_key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return s3_key

    _s3_client().put_object(
        Bucket=get_s3_bucket(),
        Key=s3_key,
        Body=data,
        ContentType=content_type,
    )
    return s3_key


def _is_within_dir(target: Path, base_dir: Path) -> bool:
    """Return True only when target resolves inside base_dir (prevents prefix/traversal bugs)."""
    return target.resolve().is_relative_to(base_dir.resolve())


def download_contract_file(s3_key: str) -> bytes:
    """Download raw contract file bytes by storage key."""
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            files_dir, _, _ = _ensure_local_dirs()
            target = (files_dir / s3_key).resolve()
            if not _is_within_dir(target, files_dir):
                raise ValueError("Invalid storage key path.")
            if not target.exists():
                raise FileNotFoundError(f"Contract file not found: {s3_key}")
            return target.read_bytes()

    try:
        response = _s3_client().get_object(Bucket=get_s3_bucket(), Key=s3_key)
        return response["Body"].read()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"NoSuchKey", "404"}:
            raise FileNotFoundError(f"Contract file not found in S3: {s3_key}") from exc
        raise


def delete_contract_file(s3_key: str) -> None:
    """Delete raw contract file bytes by storage key if present."""
    if not s3_key:
        return

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            files_dir, _, _ = _ensure_local_dirs()
            target = (files_dir / s3_key).resolve()
            if _is_within_dir(target, files_dir) and target.exists():
                target.unlink()
                parent = target.parent
                if parent != files_dir and parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
        return

    _s3_client().delete_object(Bucket=get_s3_bucket(), Key=s3_key)


# ---------------------------------------------------------------------------
# Contract metadata & analysis operations (DynamoDB or local JSON)
# ---------------------------------------------------------------------------


def save_contract(contract: ContractRecord) -> ContractRecord:
    """Create or update a contract record."""
    item = contract.model_dump(mode="json")

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, contracts_file, _ = _ensure_local_dirs()
            data = _read_json(contracts_file)
            data[contract.contract_id] = item
            _write_json(contracts_file, data)
        return contract

    table = _dynamodb_resource().Table(get_contracts_table_name())
    table.put_item(Item=item)
    return contract


def get_contract(contract_id: str) -> Optional[ContractRecord]:
    """Fetch a single contract record by ID."""
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, contracts_file, _ = _ensure_local_dirs()
            data = _read_json(contracts_file)
            raw = data.get(contract_id)
            return ContractRecord.model_validate(raw) if raw else None

    table = _dynamodb_resource().Table(get_contracts_table_name())
    response = table.get_item(Key={"contract_id": contract_id})
    raw = response.get("Item")
    return ContractRecord.model_validate(raw) if raw else None


def list_contracts() -> list[ContractRecord]:
    """Return all contracts sorted newest first."""
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, contracts_file, _ = _ensure_local_dirs()
            data = _read_json(contracts_file)
            records = [ContractRecord.model_validate(item) for item in data.values()]
    else:
        table = _dynamodb_resource().Table(get_contracts_table_name())
        items: list[dict] = []
        response = table.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        records = [ContractRecord.model_validate(item) for item in items]

    records.sort(key=lambda r: r.uploaded_at, reverse=True)
    return records


def delete_contract(contract_id: str) -> bool:
    """Delete a contract, its file in S3/local disk, and all associated case notes."""
    existing = get_contract(contract_id)
    if existing is None:
        return False

    delete_contract_file(existing.s3_key)

    # Delete all case notes belonging to this contract.
    for note in list_notes(contract_id):
        delete_note(contract_id, note.note_id)

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, contracts_file, _ = _ensure_local_dirs()
            data = _read_json(contracts_file)
            data.pop(contract_id, None)
            _write_json(contracts_file, data)
        return True

    table = _dynamodb_resource().Table(get_contracts_table_name())
    table.delete_item(Key={"contract_id": contract_id})
    return True


# ---------------------------------------------------------------------------
# Case note operations (DynamoDB or local JSON)
# ---------------------------------------------------------------------------


def create_note(contract_id: str, content: str) -> CaseNote:
    """Create and persist a new case note for a contract."""
    now = _utc_now_iso()
    note = CaseNote(
        note_id=str(uuid.uuid4()),
        contract_id=contract_id,
        content=content.strip(),
        created_at=now,
        updated_at=now,
    )
    item = note.model_dump(mode="json")

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            data[note.note_id] = item
            _write_json(notes_file, data)
        return note

    table = _dynamodb_resource().Table(get_notes_table_name())
    table.put_item(Item=item)
    return note


def list_notes(contract_id: str) -> list[CaseNote]:
    """List all case notes for a given contract, newest updated first."""
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            notes = [
                CaseNote.model_validate(item)
                for item in data.values()
                if item.get("contract_id") == contract_id
            ]
    else:
        table = _dynamodb_resource().Table(get_notes_table_name())
        items: list[dict] = []
        response = table.query(KeyConditionExpression=Key("contract_id").eq(contract_id))
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.query(
                KeyConditionExpression=Key("contract_id").eq(contract_id),
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))
        notes = [CaseNote.model_validate(item) for item in items]

    notes.sort(key=lambda n: n.updated_at, reverse=True)
    return notes


def get_note(contract_id: str, note_id: str) -> Optional[CaseNote]:
    """Fetch a single case note."""
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            raw = data.get(note_id)
            if not raw or raw.get("contract_id") != contract_id:
                return None
            return CaseNote.model_validate(raw)

    table = _dynamodb_resource().Table(get_notes_table_name())
    response = table.get_item(Key={"contract_id": contract_id, "note_id": note_id})
    raw = response.get("Item")
    return CaseNote.model_validate(raw) if raw else None


def update_note(contract_id: str, note_id: str, content: str) -> Optional[CaseNote]:
    """Update a case note's content and return the updated record."""
    existing = get_note(contract_id, note_id)
    if existing is None:
        return None

    updated = existing.model_copy(
        update={"content": content.strip(), "updated_at": _utc_now_iso()}
    )
    item = updated.model_dump(mode="json")

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            data[note_id] = item
            _write_json(notes_file, data)
        return updated

    table = _dynamodb_resource().Table(get_notes_table_name())
    table.put_item(Item=item)
    return updated


def delete_note(contract_id: str, note_id: str) -> bool:
    """Delete a single case note."""
    existing = get_note(contract_id, note_id)
    if existing is None:
        return False

    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            data.pop(note_id, None)
            _write_json(notes_file, data)
        return True

    table = _dynamodb_resource().Table(get_notes_table_name())
    table.delete_item(Key={"contract_id": contract_id, "note_id": note_id})
    return True


def search_notes(query: str) -> list[CaseNote]:
    """Search across all case notes with a case-insensitive substring match."""
    term = (query or "").strip().lower()
    if get_storage_backend() == "local":
        with _LOCAL_LOCK:
            _, _, notes_file = _ensure_local_dirs()
            data = _read_json(notes_file)
            all_notes = [CaseNote.model_validate(item) for item in data.values()]
    else:
        table = _dynamodb_resource().Table(get_notes_table_name())
        items: list[dict] = []
        response = table.scan()
        items.extend(response.get("Items", []))
        while "LastEvaluatedKey" in response:
            response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        all_notes = [CaseNote.model_validate(item) for item in items]

    if term:
        matched = [n for n in all_notes if term in n.content.lower()]
    else:
        matched = all_notes

    matched.sort(key=lambda n: n.updated_at, reverse=True)
    return matched
