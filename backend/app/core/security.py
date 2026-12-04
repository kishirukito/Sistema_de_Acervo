import json
import base64
import hmac
import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
from fastapi import Header, HTTPException, status, Depends
from app.core.config import settings

# Clave secreta para firma de tokens JWT
JWT_SECRET = getattr(settings, "JWT_SECRET", None) or settings.SUPABASE_SERVICE_ROLE_KEY or "acervo_jwt_secure_secret_2026_ciu"
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 168  # 7 días para usuarios estándar y personal
JWT_ADMIN_EXPIRE_DAYS = 90  # 3 meses exclusivamente para rol admin


def get_token_ttl_for_role(rol: str) -> timedelta:
    """Devuelve la duración del JWT según el rol: 90 días (3 meses) para admin y 7 días para el resto."""
    if str(rol or "").strip().lower() == "admin":
        return timedelta(days=JWT_ADMIN_EXPIRE_DAYS)
    return timedelta(hours=JWT_EXPIRE_HOURS)

def _b64url_encode(data: bytes) -> str:
    """Codifica bytes en base64url sin relleno '=' según RFC 7519."""
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")

def _b64url_decode(s: str) -> bytes:
    """Decodifica una cadena base64url agregando el relleno '=' si es necesario."""
    padding = 4 - (len(s) % 4)
    if padding and padding != 4:
        s += "=" * padding
    return base64.urlsafe_b64decode(s.encode("utf-8"))

def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Genera un token JWT HMAC-SHA256 estándar sin dependencias externas."""
    header = {"alg": JWT_ALGORITHM, "typ": "JWT"}
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    header_b64 = _b64url_encode(header_bytes)

    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(hours=JWT_EXPIRE_HOURS)

    payload = data.copy()
    payload.update({
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp())
    })
    payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)

    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    signature_b64 = _b64url_encode(signature)

    return f"{header_b64}.{payload_b64}.{signature_b64}"

def decode_access_token(token: str) -> Dict[str, Any]:
    """Valida y decodifica un token JWT. Lanza HTTPException si es inválido o ha expirado."""
    clean_token = token.strip()

    # Tokens de prueba/mock: permitidos ÚNICAMENTE en entorno de desarrollo
    if clean_token.startswith("secure_session_") or clean_token.startswith("secure_token_"):
        if settings.ENVIRONMENT != "development":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token de prueba no permitido en este entorno."
            )
        parts_tok = clean_token.split("_")
        user_id = parts_tok[2] if len(parts_tok) > 2 else parts_tok[-1]
        return {
            "id": user_id,
            "sub": user_id,
            "rol": "admin" if "admin" in clean_token or user_id.startswith("a0000000-0000-0000-0000-000000000001") else "alumno",
            "kind": "ADMINISTRATIVE" if user_id.startswith("a0000000-0000-0000-0000-000000000001") else "NORMAL",
            "name": "Usuario"
        }

    parts = clean_token.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Formato de token no válido."
        )

    header_b64, payload_b64, sig_b64 = parts

    # Validar estrictamente el encabezado y algoritmo HS256
    try:
        header_json = _b64url_decode(header_b64).decode("utf-8")
        header = json.loads(header_json)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Encabezado del token ilegible."
        )

    if not isinstance(header, dict) or header.get("alg") != JWT_ALGORITHM:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Algoritmo de firma de token no válido."
        )

    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    expected_sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    expected_sig_b64 = _b64url_encode(expected_sig)

    if not hmac.compare_digest(sig_b64, expected_sig_b64):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firma de token no válida o token corrupto."
        )

    try:
        payload_json = _b64url_decode(payload_b64).decode("utf-8")
        payload = json.loads(payload_json)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Carga útil del token ilegible."
        )

    exp = payload.get("exp")
    if exp is None or not isinstance(exp, (int, float)) or int(time.time()) > exp:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="El token de sesión ha expirado o no tiene expiración válida."
        )

    return payload

async def get_current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """
    Dependencia FastAPI que extrae y valida el usuario desde el encabezado Authorization Bearer.
    Devuelve diccionario con id, email, rol y kind.
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Se requiere autenticación. Encabezado Authorization ausente."
        )

    parts = authorization.strip().split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1]
    elif len(parts) == 1:
        token = parts[0]
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Formato de encabezado de autenticación no válido. Use 'Bearer <token>'."
        )

    payload = decode_access_token(token)
    user_id = payload.get("id") or payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token no contiene identificador de usuario válido."
        )

    return {
        "id": str(user_id),
        "email": payload.get("email", ""),
        "rol": payload.get("rol", "alumno"),
        "kind": payload.get("kind", "NORMAL"),
        "name": payload.get("name", "")
    }

async def require_admin(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """
    Dependencia FastAPI que valida que el usuario autenticado posea privilegios administrativos.
    Lanza HTTP 403 Forbidden si el rol no es administrativo.
    """
    rol = str(current_user.get("rol", "")).lower()
    kind = str(current_user.get("kind", "")).upper()

    is_admin = rol in ["admin", "personal", "bibliotecario", "administrative", "superadmin"] or kind == "ADMINISTRATIVE"
    if not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado. Se requieren permisos de administrador para esta operación."
        )

    return current_user

