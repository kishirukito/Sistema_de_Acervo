import json
import pytest
from app.core.security import (
    create_access_token,
    decode_access_token,
    _b64url_encode,
    get_token_ttl_for_role,
    JWT_ADMIN_EXPIRE_DAYS,
    JWT_EXPIRE_HOURS,
)
from app.core.config import settings
from fastapi import HTTPException

def test_jwt_create_and_decode():
    payload = {
        "id": "user-test-123",
        "email": "test@upd.edu.mx",
        "rol": "alumno",
        "kind": "NORMAL"
    }
    token = create_access_token(payload)
    assert isinstance(token, str)
    assert len(token.split(".")) == 3

    decoded = decode_access_token(token)
    assert decoded["id"] == "user-test-123"
    assert decoded["email"] == "test@upd.edu.mx"
    assert decoded["rol"] == "alumno"
    assert decoded["kind"] == "NORMAL"
    assert "exp" in decoded

def test_jwt_tampered_signature():
    token = create_access_token({"id": "valid-user", "rol": "admin"})
    parts = token.split(".")
    tampered = f"{parts[0]}.{parts[1]}.tampered_signature"
    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(tampered)
    assert exc_info.value.status_code == 401


def test_mock_tokens_rejected_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")

    for mock_tok in ("secure_session_user123", "secure_token_user123_999"):
        with pytest.raises(HTTPException) as exc_info:
            decode_access_token(mock_tok)
        assert exc_info.value.status_code == 401


def test_mock_tokens_allowed_in_development(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")

    decoded = decode_access_token("secure_session_a0000000-0000-0000-0000-000000000001")
    assert decoded["id"] == "a0000000-0000-0000-0000-000000000001"
    assert decoded["rol"] == "admin"


def test_jwt_rejects_non_hs256_alg(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    token = create_access_token({"id": "valid-user", "rol": "admin"})
    _, payload_b64, sig_b64 = token.split(".")
    bad_header = _b64url_encode(json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8"))
    forged = f"{bad_header}.{payload_b64}.{sig_b64}"

    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(forged)
    assert exc_info.value.status_code == 401


def test_jwt_hs256_accepted_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    token = create_access_token({"id": "prod-user-1", "rol": "admin", "kind": "ADMINISTRATIVE"})
    decoded = decode_access_token(token)
    assert decoded["id"] == "prod-user-1"
    assert decoded["rol"] == "admin"


def test_admin_jwt_expires_in_90_days_only_for_admin():
    admin_ttl = get_token_ttl_for_role("admin")
    personal_ttl = get_token_ttl_for_role("personal")
    reader_ttl = get_token_ttl_for_role("alumno")

    assert admin_ttl.days == JWT_ADMIN_EXPIRE_DAYS == 90
    assert personal_ttl.total_seconds() == JWT_EXPIRE_HOURS * 3600
    assert reader_ttl.total_seconds() == JWT_EXPIRE_HOURS * 3600

    admin_token = create_access_token(
        {"id": "admin-1", "rol": "admin", "kind": "ADMINISTRATIVE"},
        expires_delta=admin_ttl,
    )
    decoded_admin = decode_access_token(admin_token)
    assert decoded_admin["exp"] - decoded_admin["iat"] == 90 * 86400

    reader_token = create_access_token(
        {"id": "reader-1", "rol": "alumno", "kind": "NORMAL"},
        expires_delta=reader_ttl,
    )
    decoded_reader = decode_access_token(reader_token)
    assert decoded_reader["exp"] - decoded_reader["iat"] == JWT_EXPIRE_HOURS * 3600


