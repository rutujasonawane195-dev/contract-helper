"""Tests for app/storage.py covering both local mode and AWS mode (via moto)."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from app import storage
from app.models import ContractRecord


def _sample_contract(contract_id: str = "c-1") -> ContractRecord:
    return ContractRecord(
        contract_id=contract_id,
        filename="freelance_agreement.pdf",
        content_type="application/pdf",
        file_size=128,
        s3_key=f"contracts/{contract_id}/freelance_agreement.pdf",
        uploaded_at="2026-12-08T10:00:00+00:00",
    )


def test_sanitise_filename_prevents_traversal():
    assert storage.sanitise_filename("../../etc/passwd") == "passwd"
    assert storage.sanitise_filename("my contract (final)!.pdf") == "my_contract_final_.pdf"
    assert storage.sanitise_filename("...") == "contract"


def test_local_storage_contract_and_note_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))

    # File upload / download
    key = storage.upload_contract_file("c-local", "../evil path/nda.pdf", b"%PDF-1.4 test", "application/pdf")
    assert key == "contracts/c-local/nda.pdf"
    assert storage.download_contract_file(key) == b"%PDF-1.4 test"

    # Contract CRUD
    record = _sample_contract("c-local").model_copy(update={"s3_key": key})
    storage.save_contract(record)
    fetched = storage.get_contract("c-local")
    assert fetched is not None
    assert fetched.filename == "freelance_agreement.pdf"
    assert len(storage.list_contracts()) == 1

    # Notes CRUD + search
    n1 = storage.create_note("c-local", "Ask client to cap liability at 1x fees.")
    n2 = storage.create_note("c-local", "Payment net-30 is acceptable.")
    assert len(storage.list_notes("c-local")) == 2

    updated = storage.update_note("c-local", n1.note_id, "Cap liability at 2x fees.")
    assert updated is not None
    assert "2x fees" in updated.content

    hits = storage.search_notes("LIABILITY")
    assert len(hits) == 1
    assert hits[0].note_id == n1.note_id

    assert storage.delete_note("c-local", n2.note_id) is True
    assert len(storage.list_notes("c-local")) == 1

    # Deleting contract cleans up file + remaining notes
    assert storage.delete_contract("c-local") is True
    assert storage.get_contract("c-local") is None
    assert storage.list_notes("c-local") == []
    with pytest.raises(FileNotFoundError):
        storage.download_contract_file(key)


@mock_aws
def test_aws_storage_with_moto(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "aws")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("S3_BUCKET", "test-clauseguard-bucket")
    monkeypatch.setenv("DDB_CONTRACTS_TABLE", "test-contracts")
    monkeypatch.setenv("DDB_NOTES_TABLE", "test-notes")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")

    # Provision mocked S3 bucket and DynamoDB tables
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="test-clauseguard-bucket")

    ddb = boto3.client("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="test-contracts",
        KeySchema=[{"AttributeName": "contract_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "contract_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="test-notes",
        KeySchema=[
            {"AttributeName": "contract_id", "KeyType": "HASH"},
            {"AttributeName": "note_id", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "contract_id", "AttributeType": "S"},
            {"AttributeName": "note_id", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )

    # File upload & download via S3
    s3_key = storage.upload_contract_file("c-aws", "msa.docx", b"PK\x03\x04docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert storage.download_contract_file(s3_key) == b"PK\x03\x04docx"

    # Contract save & list via DynamoDB
    record = _sample_contract("c-aws").model_copy(update={"s3_key": s3_key})
    storage.save_contract(record)
    fetched = storage.get_contract("c-aws")
    assert fetched is not None
    assert fetched.contract_id == "c-aws"
    assert [c.contract_id for c in storage.list_contracts()] == ["c-aws"]

    # Notes CRUD & search via DynamoDB
    note = storage.create_note("c-aws", "Watch out for automatic renewal clause.")
    assert len(storage.list_notes("c-aws")) == 1
    updated = storage.update_note("c-aws", note.note_id, "Request 30-day opt-out before renewal.")
    assert updated is not None
    assert "opt-out" in updated.content

    results = storage.search_notes("opt-out")
    assert len(results) == 1

    # Delete contract cascades to S3 object and DynamoDB notes
    assert storage.delete_contract("c-aws") is True
    assert storage.get_contract("c-aws") is None
    assert storage.list_notes("c-aws") == []
    with pytest.raises(FileNotFoundError):
        storage.download_contract_file(s3_key)
