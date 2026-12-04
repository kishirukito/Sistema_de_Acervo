from fastapi import APIRouter, HTTPException, Depends, status
from pydantic import BaseModel, Field
from typing import Dict, Any, List, Optional
import httpx
import secrets
import time
import hashlib
import hmac
try:
    import bcrypt
except ImportError:
    bcrypt = None
from app.core.config import settings
from app.core.security import create_access_token, get_current_user, require_admin, get_token_ttl_for_role

router = APIRouter(prefix="/auth", tags=["Autenticación Segura"])


def _hash_password(plain_password: str) -> str:
    """Genera hash seguro usando bcrypt o PBKDF2-HMAC-SHA256 si bcrypt no está disponible."""
    if bcrypt:
        salt = bcrypt.gensalt(rounds=10)
        return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2:{salt}:{dk.hex()}"


def _verify_password(plain_password: str, db_hash: str) -> bool:
    """Verifica contraseña contra hash bcrypt, pbkdf2 o plain; fallback demo solo si no hay hash."""
    if not db_hash:
        return plain_password in ("admin123", "alumno123")
    if db_hash.startswith("plain:"):
        return hmac.compare_digest(plain_password, db_hash[6:])
    if db_hash.startswith("pbkdf2:"):
        parts = db_hash.split(":", 2)
        if len(parts) != 3:
            return False
        _, salt, expected_hex = parts
        dk = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt.encode("utf-8"), 200_000)
        return hmac.compare_digest(dk.hex(), expected_hex)
    try:
        if bcrypt:
            return bcrypt.checkpw(plain_password.encode("utf-8"), db_hash.encode("utf-8"))
    except Exception:
        return False
    return False

# ---------------------------------------------------------------------------
# In-memory store for pending password-reset requests (no DB migration needed)
# Key: user_id (str), Value: {email, nombre, requested_at (epoch float)}
# ---------------------------------------------------------------------------
_reset_requests: Dict[str, Dict[str, Any]] = {}

# Simple rate-limit: last request timestamp per email
_rate_limit: Dict[str, float] = {}
_RATE_LIMIT_SECONDS = 600  # 10 minutes

class LoginRequest(BaseModel):
    email: str
    password: str
    remember_me: bool = False

@router.post("/login")
async def login(req: LoginRequest):
    email = req.email.strip().lower()
    url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?email=eq.{email}&select=id,rol,email,password_hash,nombre_completo,matricula_o_nomina,dependencia_o_area,carrera_id,estado,created_at,telefono,avatar_url,carreras(id,nivel,nombre)"
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"
    }

    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=headers)
        if resp.status_code == 400:
            # Fallback if carreras table relationship or extra fields differ
            fallback_url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?email=eq.{email}&select=id,rol,email,password_hash,nombre_completo,matricula_o_nomina,dependencia_o_area,carrera_id,estado,created_at"
            resp = await client.get(fallback_url, headers=headers)
        if resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Error de conexión con la base de datos")
        users = resp.json()

    if not users:
        raise HTTPException(status_code=401, detail="El correo o la contraseña son incorrectos.")

    user = users[0]

    # Verify password hash using bcrypt / pbkdf2 / plain
    db_hash = user.get("password_hash") or ""
    matches = _verify_password(req.password, db_hash)

    if not matches:
        raise HTTPException(status_code=401, detail="El correo o la contraseña son incorrectos.")

    if user.get("estado") == "inactivo":
        raise HTTPException(status_code=403, detail="Tu cuenta se encuentra inactiva. Por favor contacta al administrador.")
    if user.get("estado") == "suspendido":
        raise HTTPException(status_code=403, detail="Tu cuenta está suspendida por infracciones o cargos pendientes. Contacta a administración.")

    is_admin = user.get("rol") in ["admin", "personal", "bibliotecario"]
    role = "ADMIN" if user.get("rol") == "admin" else ("LIBRARIAN" if user.get("rol") in ["personal", "bibliotecario"] else None)
    
    dep = (user.get("dependencia_o_area") or "").lower()
    category = "STUDENT"
    if "docente" in dep or "profesor" in dep:
        category = "TEACHER"
    elif "egresado" in dep:
        category = "GRADUATE"

    # Carrera info si existe
    carrera_info = user.get("carreras") if isinstance(user.get("carreras"), dict) else None
    career_name = carrera_info.get("nombre") if carrera_info else (user.get("dependencia_o_area") or "")

    user_payload = {
        "id": user["id"],
        "name": user["nombre_completo"] or "Usuario",
        "email": user["email"],
        "phone": user.get("telefono") or "",
        "kind": "ADMINISTRATIVE" if is_admin else "NORMAL",
        "role": role,
        "category": category if not is_admin else None,
        "status": "ACTIVE" if user["estado"] == "activo" else "INACTIVE",
        "identifierCode": user.get("matricula_o_nomina") or "",
        "departmentOrCareer": career_name,
        "dependenciaOArea": user.get("dependencia_o_area") or "",
        "carreraId": user.get("carrera_id"),
        "carrera": carrera_info,
        "avatarUrl": user.get("avatar_url") or None,
        "createdAt": user.get("created_at") or "",
    }

    redirect_url = "/admin/dashboard" if is_admin else "/user/home"

    token_rol = user.get("rol") or ("admin" if is_admin else "alumno")
    token = create_access_token(
        {
            "sub": user["id"],
            "id": user["id"],
            "email": user["email"],
            "rol": token_rol,
            "kind": "ADMINISTRATIVE" if is_admin else "NORMAL",
            "name": user["nombre_completo"] or "Usuario"
        },
        expires_delta=get_token_ttl_for_role(token_rol),
    )

    return {
        "success": True,
        "user": user_payload,
        "redirectUrl": redirect_url,
        "token": token
    }

class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, description="Contraseña actual")
    new_password: str = Field(..., min_length=8, description="Nueva contraseña (mínimo 8 caracteres)")

@router.patch("/password")
async def change_password(
    req: ChangePasswordRequest,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Cambia la contraseña del usuario autenticado previa verificación de la contraseña actual.
    Actualiza el hash bcrypt en Supabase.
    """
    user_id = str(current_user.get("id") or "").strip()
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Usuario no autenticado.")

    url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?id=eq.{user_id}&select=id,password_hash"
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url, headers=headers)
        if not resp.is_success or not resp.json():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado en base de datos.")
        
        user_row = resp.json()[0]
        db_hash = user_row.get("password_hash") or ""

        # Verificar contraseña actual
        current_valid = _verify_password(req.current_password, db_hash)

        if not current_valid:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="La contraseña actual ingresada es incorrecta.")

        # Generar nuevo hash seguro
        new_hash = _hash_password(req.new_password)

        # Actualizar en Supabase
        patch_url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?id=eq.{user_id}"
        patch_resp = await client.patch(patch_url, headers=headers, json={"password_hash": new_hash})
        if not patch_resp.is_success:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Error al actualizar la contraseña en la base de datos.")

        return {
            "success": True,
            "message": "Contraseña actualizada exitosamente."
        }


# ---------------------------------------------------------------------------
# Forgot-password: user submits email → admin gets an in-app alert
# ---------------------------------------------------------------------------

class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=3, description="Correo del usuario")


@router.post("/forgot-password")
async def forgot_password(req: ForgotPasswordRequest):
    """
    Recibe la solicitud de restablecimiento de contraseña de un usuario.
    Siempre responde con el mismo mensaje genérico para no revelar qué correos están registrados.
    Si la cuenta existe y está activa, almacena la solicitud en memoria para que el admin la vea.
    """
    _GENERIC_MSG = {"message": "Si el correo está registrado, hemos notificado al administrador de tu solicitud."}
    email = req.email.strip().lower()

    # Rate limit: máx 1 solicitud por correo cada 10 minutos
    now = time.time()
    if email in _rate_limit and (now - _rate_limit[email]) < _RATE_LIMIT_SECONDS:
        return _GENERIC_MSG  # Silently ignore

    url = (
        f"{settings.SUPABASE_URL}/rest/v1/usuarios"
        f"?email=eq.{email}&select=id,nombre_completo,email,estado"
    )
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
            users = resp.json() if resp.is_success else []
    except Exception:
        users = []

    if users:
        u = users[0]
        if u.get("estado") == "activo":
            _reset_requests[str(u["id"])] = {
                "user_id": str(u["id"]),
                "email": u["email"],
                "nombre": u.get("nombre_completo") or u["email"],
                "requested_at": now,
            }
            _rate_limit[email] = now

    return _GENERIC_MSG


@router.get("/forgot-password/pending")
async def get_pending_reset_requests(
    current_user: Dict[str, Any] = Depends(require_admin),
):
    """Devuelve la lista de solicitudes pendientes de restablecimiento (solo admin)."""
    return list(_reset_requests.values())


@router.delete("/forgot-password/pending/{user_id}")
async def clear_reset_request(
    user_id: str,
    current_user: Dict[str, Any] = Depends(require_admin),
):
    """Elimina una solicitud pendiente una vez que el admin la gestionó (solo admin)."""
    _reset_requests.pop(user_id, None)
    return {"message": "Solicitud eliminada."}

