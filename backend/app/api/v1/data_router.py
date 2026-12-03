from fastapi import APIRouter, HTTPException, Depends, status
import time
import asyncio
import httpx
import logging
import secrets
try:
    import bcrypt
except ImportError:
    bcrypt = None
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
from app.core.config import settings
from app.services.supabase_service import supabase_service
from app.services.vector_service import VectorService
from app.core.security import get_current_user, require_admin
from app.schemas.book_schema import BookCreateSchema, BookUpdateSchema
from app.api.v1.reports_router import invalidate_siabuc_cache
from app.api.v1.auth_router import _reset_requests
from typing import List, Dict, Any, Optional

router = APIRouter(prefix="/data", tags=["Datos Seguros de Supabase"])

# ==============================================================================
# CACHÉ EN MEMORIA PARA ENTIDADES FRECUENTES Y DASHBOARD
# ==============================================================================
_data_cache: Dict[str, Dict[str, Any]] = {}
_inflight_snapshot_task: Optional[asyncio.Task] = None
_dashboard_cache_epoch: int = 0
DATA_CACHE_TTL = 60.0        # segundos para tablas operativas
LOOKUP_CACHE_TTL = 300.0     # segundos para catálogos casi estáticos
DASHBOARD_STALE_TTL = 300.0  # ventana SWR para servir al instante y refrescar en background

def get_cached_data(key: str) -> Optional[Any]:
    cache_entry = _data_cache.get(key)
    if cache_entry and cache_entry.get("data") is not None:
        if time.time() < cache_entry.get("expires_at", 0.0):
            return cache_entry["data"]
    return None

def set_cached_data(key: str, data: Any, ttl: float = DATA_CACHE_TTL, stale_ttl: float = 0.0) -> None:
    now = time.time()
    _data_cache[key] = {
        "data": data,
        "expires_at": now + ttl,
        "stale_until": now + ttl + stale_ttl,
    }

def invalidate_data_cache(*keys: str) -> None:
    """Invalida claves específicas del caché operativo y siempre limpia dashboard_snapshot."""
    global _dashboard_cache_epoch, _inflight_snapshot_task
    _dashboard_cache_epoch += 1
    _inflight_snapshot_task = None
    _data_cache.pop("dashboard_snapshot", None)
    for key in keys:
        if key == "solicitudes":
            for k in list(_data_cache.keys()):
                if k == "solicitudes_admin" or k.startswith("solicitudes_user:"):
                    _data_cache.pop(k, None)
        else:
            _data_cache.pop(key, None)

def invalidate_books_cache() -> None:
    """Invalida inmediatamente el caché de catálogo de libros y dashboard."""
    invalidate_data_cache("libros")

def invalidate_carreras_cache() -> None:
    """Invalida inmediatamente el caché de carreras."""
    invalidate_data_cache("carreras")

@router.get("/usuarios", response_model=List[Dict[str, Any]])
async def get_all_usuarios(admin: Dict[str, Any] = Depends(require_admin)):
    """Obtiene todos los usuarios de Supabase con carreras (caché 60s). Requiere rol administrativo."""
    cached = get_cached_data("usuarios")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_users()
        set_cached_data("usuarios", data)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar el catálogo de usuarios."
        )

@router.get("/usuarios/{user_id}")
async def get_usuario_by_id(
    user_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Obtiene los datos actualizados de un usuario por su ID.
    - Los administradores pueden consultar cualquier usuario.
    - Un usuario lector o alumno solo puede consultar su propio perfil.
    """
    clean_id = str(user_id).strip()
    if not clean_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ID de usuario inválido.")

    user_role = str(current_user.get("rol") or "").lower()
    user_kind = str(current_user.get("kind") or "").upper()
    is_admin = user_role in ["admin", "superadmin"] or user_kind in ["ADMINISTRATIVE", "ADMIN", "SUPERADMIN"]

    auth_id = str(current_user.get("id") or "").strip()
    if not is_admin and auth_id != clean_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes autorización para consultar el perfil de otro usuario."
        )

    try:
        url = f"{supabase_service.base_url}/usuarios?id=eq.{clean_id}&select=id,rol,email,nombre_completo,matricula_o_nomina,dependencia_o_area,carrera_id,estado,created_at,telefono,avatar_url,carreras(id,nivel,nombre)"
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=supabase_service.headers)
            if resp.status_code == 400:
                fallback_url = f"{supabase_service.base_url}/usuarios?id=eq.{clean_id}&select=id,rol,email,nombre_completo,matricula_o_nomina,dependencia_o_area,carrera_id,estado,created_at,telefono"
                resp = await client.get(fallback_url, headers=supabase_service.headers)
            if not resp.is_success or not resp.json():
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
            return resp.json()[0]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error interno al obtener usuario: {str(e)}"
        )

@router.post("/usuarios")
async def post_usuario(
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Crea un nuevo usuario en Supabase. Requiere rol administrativo.
    - Genera password_hash bcrypt con contraseña temporal 'Acervo2026!'.
    - Resuelve tipo_usuario_id según el rol enviado.
    - Valida campos NOT NULL antes de enviar a Supabase (devuelve HTTP 422 descriptivo).
    """
    # --- Mapeo rol → (enum_user_rol, tipo_usuario_id) ---
    ROL_TO_DB = {
        "admin": ("admin", 1),
        "personal": ("personal", 1),
        "docente": ("lector", 2),
        "maestro": ("lector", 2),
        "lector": ("lector", 3),
        "alumno": ("lector", 3),
        "egresado": ("lector", 4),
        "tesista": ("lector", 4),
        "externo": ("lector", 5),
    }
    raw_rol = str(payload.get("rol") or "lector").lower().strip()
    rol, tipo_usuario_id = ROL_TO_DB.get(raw_rol, ("lector", 3))

    # --- Campos requeridos ---
    nombre   = (payload.get("nombre_completo") or payload.get("fullName") or "").strip()
    email    = (payload.get("email") or "").strip().lower()
    matricula = (payload.get("matricula_o_nomina") or payload.get("borrowerCode") or "").strip()

    errors = []
    if not nombre:
        errors.append("nombre_completo es requerido.")
    if not email or "@" not in email:
        errors.append("email válido es requerido.")
    if not matricula:
        errors.append("matricula_o_nomina (borrowerCode) es requerido.")
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Datos incompletos para crear el usuario.", "errors": errors}
        )

    # --- Generar password_hash con bcrypt (contraseña temporal) ---
    try:
        import bcrypt as _bcrypt
        default_pw = "Acervo2026!"
        pw_hash = _bcrypt.hashpw(default_pw.encode("utf-8"), _bcrypt.gensalt(rounds=12)).decode("utf-8")
    except Exception:
        # Fallback si bcrypt no está disponible (entorno sin la lib)
        import hashlib
        pw_hash = hashlib.sha256(b"Acervo2026!").hexdigest()

    carrera_id_val = payload.get("carrera_id") or payload.get("carreraId") or None
    if carrera_id_val == "":
        carrera_id_val = None

    dep_val = (payload.get("dependencia_o_area") or payload.get("dependenciaOArea") or "").strip() or None

    user_row = {
        "nombre_completo": nombre,
        "email": email,
        "password_hash": pw_hash,
        "tipo_usuario_id": tipo_usuario_id,
        "telefono": (payload.get("telefono") or payload.get("phone") or "").strip() or None,
        "matricula_o_nomina": matricula,
        "rol": rol,
        "carrera_id": carrera_id_val,
        "dependencia_o_area": dep_val,
        "estado": payload.get("estado", "activo"),
    }

    try:
        created = await supabase_service.create_user(user_row)
        invalidate_data_cache("usuarios")
        invalidate_siabuc_cache()
        return created
    except Exception as e:
        err_str = str(e)
        resp_text = ""
        status_code = getattr(getattr(e, "response", None), "status_code", None)
        if hasattr(e, "response") and hasattr(e.response, "text"):
            resp_text = str(e.response.text).lower()

        full_err = f"{err_str} {resp_text}".lower()
        if status_code == 409 or "409" in err_str or "duplicate" in full_err or "unique" in full_err or "23505" in full_err:
            if "email" in full_err:
                detail = "Ya existe un usuario registrado con ese correo electrónico."
            elif "matricula" in full_err or "borrower" in full_err:
                detail = "Ya existe un usuario registrado con esa matrícula o código."
            else:
                detail = "Ya existe un usuario registrado con ese correo electrónico o matrícula/código."
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=detail
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al crear usuario en la base de datos: {err_str}"
        )

@router.post("/usuarios/bulk")
async def bulk_create_usuarios(
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Importación masiva de usuarios/alumnos en lote (CSV / Excel).
    Procesa una lista de registros, genera contraseñas temporales y tipos de usuario.
    Retorna métricas de total, importados con éxito y lista de errores por fila.
    """
    items = payload.get("items") or payload.get("usuarios") or []
    if not isinstance(items, list) or len(items) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Se requiere una lista de usuarios en el campo 'items'."
        )

    ROL_TO_TIPO = {
        "admin": 1, "personal": 1, "bibliotecario": 1,
        "docente": 2, "profesor": 2, "maestro": 2,
        "lector": 3, "alumno": 3, "estudiante": 3,
        "egresado": 4, "tesista": 4,
        "externo": 5,
    }

    try:
        import bcrypt as _bcrypt
        default_pw = "Acervo2026!"
        pw_hash = _bcrypt.hashpw(default_pw.encode("utf-8"), _bcrypt.gensalt(rounds=12)).decode("utf-8")
    except Exception:
        import hashlib
        pw_hash = hashlib.sha256(b"Acervo2026!").hexdigest()

    sem_usr = asyncio.Semaphore(5)

    async def process_single_user(idx: int, item: Dict[str, Any]) -> Dict[str, Any]:
        async with sem_usr:
            try:
                nombre = str(item.get("nombre_completo") or item.get("fullName") or item.get("nombre") or "").strip()
                email = str(item.get("email") or item.get("correo") or "").strip().lower()
                matricula = str(item.get("matricula_o_nomina") or item.get("matricula") or item.get("borrowerCode") or item.get("codigo") or "").strip()

                if not nombre:
                    return {
                        "ok": False,
                        "row": idx,
                        "identifier": matricula or email or f"Fila {idx}",
                        "error": "El nombre completo es obligatorio."
                    }

                if not email or "@" not in email:
                    return {
                        "ok": False,
                        "row": idx,
                        "identifier": matricula or nombre or f"Fila {idx}",
                        "error": "El correo electrónico es inválido o está ausente."
                    }

                if not matricula:
                    return {
                        "ok": False,
                        "row": idx,
                        "identifier": email or nombre or f"Fila {idx}",
                        "error": "La matrícula o código de usuario es obligatorio."
                    }

                rol_raw = str(item.get("rol") or item.get("role") or "alumno").lower().strip()
                tipo_usuario_id = ROL_TO_TIPO.get(rol_raw, 3)

                rol_norm = "lector"
                if rol_raw in ["admin", "personal", "bibliotecario"]:
                    rol_norm = "personal" if rol_raw == "personal" else "admin"
                elif rol_raw in ["docente", "profesor", "maestro"]:
                    rol_norm = "docente"

                carrera_id_val = item.get("carrera_id") or item.get("carreraId") or None
                dep_val = (item.get("dependencia_o_area") or item.get("dependenciaOArea") or item.get("carrera") or "").strip() or None

                user_row = {
                    "nombre_completo": nombre,
                    "email": email,
                    "password_hash": pw_hash,
                    "tipo_usuario_id": tipo_usuario_id,
                    "telefono": str(item.get("telefono") or item.get("phone") or "").strip() or None,
                    "matricula_o_nomina": matricula,
                    "rol": rol_norm,
                    "carrera_id": carrera_id_val,
                    "dependencia_o_area": dep_val,
                    "estado": item.get("estado", "activo"),
                }

                res = await supabase_service.create_user(user_row)
                return {
                    "ok": True,
                    "row": idx,
                    "id": res.get("id"),
                    "nombre": nombre,
                    "matricula": matricula,
                    "email": email
                }
            except Exception as e:
                err_str = str(e)
                if "duplicate" in err_str.lower() or "unique" in err_str.lower() or "23505" in err_str:
                    error_desc = "La matrícula o el correo ya se encuentra registrado."
                else:
                    error_desc = f"Error al insertar: {err_str[:120]}"
                return {
                    "ok": False,
                    "row": idx,
                    "identifier": matricula or email or f"Fila {idx}",
                    "error": error_desc
                }

    user_tasks = [process_single_user(idx, item) for idx, item in enumerate(items, start=1)]
    user_results = await asyncio.gather(*user_tasks)

    successful = []
    failed = []

    for r in sorted(user_results, key=lambda x: x["row"]):
        is_ok = r.pop("ok")
        if is_ok:
            successful.append(r)
        else:
            failed.append(r)

    if successful:
        invalidate_data_cache("usuarios")
        invalidate_siabuc_cache()

    return {
        "total": len(items),
        "successful_count": len(successful),
        "failed_count": len(failed),
        "successful": successful,
        "failed": failed
    }

@router.get("/tipos-prestamo", response_model=List[Dict[str, Any]])
async def get_all_tipos_prestamo(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Obtiene los tipos de préstamo activos del sistema con caché de 5 min."""
    cached = get_cached_data("tipos_prestamo")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_loan_types()
        set_cached_data("tipos_prestamo", data, LOOKUP_CACHE_TTL)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar los tipos de préstamo."
        )

@router.get("/carreras", response_model=List[Dict[str, Any]])
async def get_all_carreras(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Obtiene las carreras universitarias de la UNIPOLI ordenadas por nivel y nombre con caché de 5 min."""
    cached = get_cached_data("carreras")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_carreras()
        set_cached_data("carreras", data, LOOKUP_CACHE_TTL)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar el catálogo de carreras."
        )

@router.get("/instituciones", response_model=List[Dict[str, Any]])
async def get_all_instituciones(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Obtiene las instituciones y bibliotecas en convenio activas con caché de 5 min."""
    cached = get_cached_data("instituciones")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_instituciones()
        set_cached_data("instituciones", data, LOOKUP_CACHE_TTL)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar las instituciones en convenio."
        )

@router.post("/instituciones")
async def create_institucion(
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """Registra una nueva institución o biblioteca externa en convenio. Requiere rol administrativo."""
    try:
        created = await supabase_service.create_institucion(payload)
        invalidate_data_cache("instituciones")
        invalidate_siabuc_cache()
        return created
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al registrar la institución en convenio."
        )

@router.get("/prestamos", response_model=List[Dict[str, Any]])
async def get_all_prestamos(admin: Dict[str, Any] = Depends(require_admin)):
    """Obtiene todos los préstamos institucionales de Supabase con caché de 60s. Requiere rol administrativo."""
    cached = get_cached_data("prestamos")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_loans()
        set_cached_data("prestamos", data)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar el registro general de préstamos."
        )

@router.get("/prestamos/{loan_id}")
async def get_prestamo_by_id(
    loan_id: str,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """Obtiene un préstamo específico por su ID. Requiere rol administrativo."""
    clean_id = str(loan_id).strip()
    try:
        loan = await supabase_service.get_loan_by_id(clean_id)
        if not loan:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Préstamo no encontrado.")
        return loan
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar el préstamo."
        )

@router.get("/mis-prestamos", response_model=List[Dict[str, Any]])
async def get_mis_prestamos(current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    CORRECCIÓN 2: Consulta exclusivamente los préstamos del usuario autenticado.
    Extrae el usuario_id del token JWT validado y filtra únicamente sus registros.
    """
    user_id = current_user.get("id")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identificador de usuario no válido en el token."
        )
    try:
        return await supabase_service.get_user_loans(user_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar los préstamos personales."
        )

@router.get("/tipos-material", response_model=List[Dict[str, Any]])
async def get_tipos_material(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Obtiene el catálogo normalizado de tipos de material (Libro, Tesis, Donación, etc.) con caché de 5 min."""
    cached = get_cached_data("tipos_material")
    if cached is not None:
        return cached
    try:
        data = await supabase_service.get_tipos_material()
        set_cached_data("tipos_material", data, LOOKUP_CACHE_TTL)
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al consultar los tipos de material."
        )

def _normalize_person_text(value: str) -> str:
    import unicodedata
    import re
    nfkd = unicodedata.normalize("NFKD", value or "")
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", ascii_str)).strip()


def _is_thesis_row(book: Dict[str, Any]) -> bool:
    if book.get("tipo_material_id") == 2:
        return True
    tm = book.get("tipos_material")
    if isinstance(tm, dict) and "tesis" in str(tm.get("nombre") or "").lower():
        return True
    return False


def _filter_libros_for_user(
    libros: List[Dict[str, Any]],
    current_user: Dict[str, Any],
    user_record: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    user_role = str(current_user.get("rol") or "").lower()
    user_kind = str(current_user.get("kind") or "").upper()
    if user_role in ("admin", "superadmin", "bibliotecario") or user_kind in ("ADMINISTRATIVE", "ADMIN", "SUPERADMIN"):
        return libros

    uid = str(current_user.get("id") or "")
    full_name = str((user_record or {}).get("nombre_completo") or current_user.get("name") or "")
    identifier = str((user_record or {}).get("matricula_o_nomina") or "").strip().lower()
    user_tokens = [t for t in _normalize_person_text(full_name).split(" ") if t]

    visible: List[Dict[str, Any]] = []
    for book in libros:
        if not _is_thesis_row(book):
            visible.append(book)
            continue

        if uid and str(book.get("creado_por_id") or "") == uid:
            visible.append(book)
            continue

        if len(identifier) >= 4:
            dewey = str(book.get("clasificacion_dewey") or "").lower()
            isbn = str(book.get("isbn") or "").lower()
            if identifier in dewey or identifier in isbn:
                visible.append(book)
                continue

        if len(user_tokens) >= 2:
            autores = [
                str((la.get("autores") or {}).get("nombre") or "")
                for la in (book.get("libro_autores") or [])
                if isinstance(la, dict)
            ]
            author_tokens = [t for t in _normalize_person_text(" ".join(autores)).split(" ") if t]
            if len(author_tokens) >= 2 and (
                all(t in author_tokens for t in user_tokens)
                or all(t in user_tokens for t in author_tokens)
            ):
                visible.append(book)

    return visible


@router.get("/libros", response_model=List[Dict[str, Any]])
async def get_all_libros(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Obtiene el catálogo de libros con autores y ejemplares con caché de 60s. Requiere usuario autenticado."""
    cached = get_cached_data("libros")
    if cached is None:
        try:
            cached = await supabase_service.get_catalog()
            set_cached_data("libros", cached)
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Error al consultar el catálogo de libros."
            )

    user_role = str(current_user.get("rol") or "").lower()
    user_kind = str(current_user.get("kind") or "").upper()
    if user_role in ("admin", "superadmin", "bibliotecario") or user_kind in ("ADMINISTRATIVE", "ADMIN", "SUPERADMIN"):
        return cached

    user_record = None
    try:
        user_record = await supabase_service.get_user_by_id(str(current_user.get("id") or ""))
    except Exception:
        user_record = None
    return _filter_libros_for_user(cached, current_user, user_record)

@router.post("/prestamos")
async def create_prestamo(
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Registra un nuevo préstamo en mostrador o interbibliotecario. Requiere rol administrativo.
    Asigna automáticamente autorizado_por_id con el admin en sesión e invalida cachés de libros y reportes.
    """
    try:
        admin_id = admin.get("id") or admin.get("sub")
        res = await supabase_service.create_loan(payload, authorized_by_admin_id=admin_id)
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        return res
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(f"[ERROR create_prestamo] {type(e).__name__}: {e}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al registrar el préstamo en el sistema. ({type(e).__name__}: {str(e)[:200]})"
        )

@router.post("/libros")
async def create_libro(
    payload: BookCreateSchema,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Registra un nuevo libro completo en Supabase con validaciones estrictas Pydantic.
    Requiere rol administrativo. Invalida cachés de libros y reportes.
    Garantiza HTTP 422 ante desbordamiento de campos y HTTP 409 ante duplicidad de ISBN.
    """
    try:
        res = await supabase_service.create_book(payload.model_dump())
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        # Sincronización automática de embeddings
        if isinstance(res, dict) and res.get("id"):
            asyncio.create_task(VectorService.index_single_book(res["id"]))
        return res
    except HTTPException:
        raise
    except Exception as e:
        err_msg = str(e)
        if "23505" in err_msg or "duplicate key" in err_msg or "registrado" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El código ISBN ya se encuentra registrado en el acervo"
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al registrar el título en el catálogo."
        )

@router.post("/libros/bulk")
async def bulk_create_libros(
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Importación masiva de libros en lote (CSV / Excel).
    Procesa una lista de libros, valida unicidad y crea autores, temas, ejemplares.
    Retorna métricas de total, importados con éxito y lista de errores por fila.
    """
    items = payload.get("items") or payload.get("libros") or []
    if not isinstance(items, list) or len(items) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Se requiere una lista de libros en el campo 'items'."
        )

    sem_lib = asyncio.Semaphore(5)

    async def process_single_book(idx: int, item: Dict[str, Any]) -> Dict[str, Any]:
        async with sem_lib:
            try:
                isbn = str(item.get("isbn") or "").strip()
                titulo = str(item.get("titulo") or item.get("title") or "").strip()
                if not titulo:
                    return {
                        "ok": False,
                        "row": idx,
                        "identifier": isbn or f"Fila {idx}",
                        "error": "El título del libro es obligatorio."
                    }

                # Adaptar claves comunes de plantillas Excel/CSV
                portada_val = str(item.get("portada_url") or item.get("url_img") or item.get("imagen") or "").strip()
                resumen_val = str(item.get("resumen") or item.get("descripcion") or item.get("description") or "").strip()
                book_payload = {
                    "isbn": isbn,
                    "titulo": titulo,
                    "autor": str(item.get("autor") or item.get("author") or "Autor Desconocido").strip(),
                    "editorial": str(item.get("editorial") or item.get("publisher") or "Editorial General").strip(),
                    "anio_publicacion": item.get("anio_publicacion") or item.get("anio") or item.get("publishYear") or 2024,
                    "categoria": str(item.get("categoria") or item.get("clasificacion_dewey") or item.get("dewey") or "000").strip(),
                    "ejemplares_iniciales": item.get("ejemplares_iniciales") or item.get("ejemplares") or item.get("copias") or 1,
                    "ubicacion": str(item.get("ubicacion") or item.get("location") or "Estante General").strip(),
                    "edicion": str(item.get("edicion") or item.get("edition") or "1ra Edición").strip(),
                    "resumen": resumen_val,
                    "descripcion": resumen_val,
                    "portada_url": portada_val or None,
                }

                res = await supabase_service.create_book(book_payload)
                book_id = res.get("id") if isinstance(res, dict) else None
                return {
                    "ok": True,
                    "row": idx,
                    "id": book_id,
                    "titulo": titulo,
                    "isbn": isbn
                }
            except Exception as e:
                err_msg = str(e)
                if "23505" in err_msg or "duplicate key" in err_msg or "registrado" in err_msg:
                    error_desc = f"El ISBN {item.get('isbn')} ya se encuentra registrado."
                else:
                    error_desc = f"Error al procesar registro: {err_msg[:120]}"
                return {
                    "ok": False,
                    "row": idx,
                    "identifier": item.get("isbn") or item.get("titulo") or f"Fila {idx}",
                    "error": error_desc
                }

    book_tasks = [process_single_book(idx, item) for idx, item in enumerate(items, start=1)]
    raw_results = await asyncio.gather(*book_tasks)

    successful = []
    failed = []
    successful_ids = []

    for r in sorted(raw_results, key=lambda x: x["row"]):
        is_ok = r.pop("ok")
        if is_ok:
            successful.append(r)
            if r.get("id"):
                successful_ids.append(r["id"])
        else:
            failed.append(r)

    # Programar indexación vectorial en segundo plano de manera no bloqueante
    if successful_ids:
        asyncio.create_task(VectorService.index_books_batch_bg(successful_ids))

    invalidate_siabuc_cache()
    invalidate_books_cache()

    return {
        "total": len(items),
        "successful_count": len(successful),
        "failed_count": len(failed),
        "successful": successful,
        "failed": failed
    }

@router.delete("/libros/{book_id}")
async def delete_libro(
    book_id: str,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Elimina un libro del catálogo en Supabase.
    Requiere rol administrativo (ADMINISTRATIVE / ADMIN / SUPERADMIN).
    Valida existencia (404) e integridad referencial contra préstamos activos (409).
    """
    clean_id = str(book_id).strip()
    if not clean_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Identificador de libro inválido."
        )

    try:
        result = await supabase_service.delete_book(clean_id)
        if result.get("status") == "not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró el libro con ID {clean_id}."
            )
        if result.get("status") == "active_loans":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=result.get("message") or "No es posible eliminar el libro porque cuenta con ejemplares en préstamo activo."
            )
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        # Eliminar del índice vectorial de forma asíncrona
        asyncio.create_task(VectorService.remove_book(clean_id))
        return {
            "deleted": True,
            "id": clean_id,
            "message": f'El libro "{result.get("title")}" fue retirado exitosamente del acervo bibliotecario.'
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al procesar la eliminación del libro."
        )

@router.delete("/usuarios/{user_id}")
async def delete_usuario(
    user_id: str,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Elimina un usuario de Supabase.
    Requiere rol administrativo.
    Valida existencia (404) y rechaza si tiene préstamos activos (409).
    """
    clean_id = str(user_id).strip()
    if not clean_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Identificador de usuario inválido."
        )

    try:
        result = await supabase_service.delete_user(clean_id)
        if result.get("status") == "not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró el usuario con ID {clean_id}."
            )
        if result.get("status") == "active_loans":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=result.get("message") or "No es posible eliminar el usuario porque tiene préstamos activos."
            )
        invalidate_data_cache("usuarios")
        invalidate_siabuc_cache()
        return {
            "deleted": True,
            "id": clean_id,
            "message": f'Usuario "{result.get("name")}" eliminado correctamente.'
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al procesar la eliminación del usuario."
        )

@router.delete("/prestamos/{loan_id}")
async def delete_prestamo(
    loan_id: str,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Elimina un préstamo en Supabase.
    Requiere rol administrativo. Restaura ejemplar a 'disponible' si estaba activo.
    """
    clean_id = str(loan_id).strip()
    if not clean_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Identificador de préstamo inválido."
        )

    try:
        result = await supabase_service.delete_loan(clean_id)
        if result.get("status") == "not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró el préstamo con ID {clean_id}."
            )
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        return {
            "deleted": True,
            "id": clean_id,
            "message": "Registro de préstamo eliminado correctamente."
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al procesar la eliminación del préstamo."
        )

@router.patch("/libros/{book_id}")
async def patch_libro(
    book_id: str,
    payload: BookUpdateSchema,
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Actualiza la información de un libro en Supabase con validaciones Pydantic.
    Requiere rol administrativo (ADMINISTRATIVE / ADMIN / SUPERADMIN).
    """
    clean_id = str(book_id).strip()
    if not clean_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ID de libro inválido.")
    try:
        result = await supabase_service.update_book(clean_id, payload.model_dump(exclude_unset=True))
        if result.get("status") == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No se encontró el libro con ID {clean_id}.")
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        # Sincronización automática de embeddings
        asyncio.create_task(VectorService.index_single_book(clean_id))
        return {"updated": True, "id": clean_id, "data": result.get("data")}
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error interno al actualizar el libro: {str(e)}")

@router.patch("/usuarios/{user_id}")
async def patch_usuario(
    user_id: str,
    payload: Dict[str, Any],
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Actualiza la información de un usuario en Supabase.
    - Si es Admin, puede actualizar cualquier usuario y campos (incluyendo carrera_id, rol, estado).
    - Si es el propio usuario autenticado (ej. estudiante/lector):
      - SOLO puede actualizar su propio perfil (user_id == current_user['id']).
      - Si intenta modificar carrera_id, carreraId, dependencia_o_area, rol o estado, se rechaza con HTTP 403 Forbidden.
      - Solo se le permite actualizar nombre_completo, telefono, avatar, etc.
    """
    clean_id = str(user_id).strip()
    if not clean_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ID de usuario inválido.")

    user_role = str(current_user.get("rol") or "").lower()
    user_kind = str(current_user.get("kind") or "").upper()
    is_admin = user_role in ["admin", "superadmin"] or user_kind in ["ADMINISTRATIVE", "ADMIN", "SUPERADMIN"]

    # Validación de permisos y regla de negocio
    if not is_admin:
        auth_id = str(current_user.get("id") or "").strip()
        if auth_id != clean_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para modificar el perfil de otro usuario."
            )
        
        # Validar intento de cambio de carrera o campos protegidos
        forbidden_fields = ["carrera_id", "carreraId", "dependencia_o_area", "rol", "role", "estado", "status", "matricula_o_nomina"]
        for field in forbidden_fields:
            if field in payload and payload[field] is not None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Los estudiantes o usuarios lectores no tienen autorización para modificar su carrera universitaria o área asignada. Para cambios, acude a Servicios Escolares o Administración."
                )

    try:
        result = await supabase_service.update_user(clean_id, payload)
        if result.get("status") == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No se encontró el usuario con ID {clean_id}.")
        invalidate_data_cache("usuarios")
        invalidate_siabuc_cache()
        return {"updated": True, "id": clean_id, "data": result.get("data")}
    except HTTPException:
        raise
    except Exception as exc:
        err_msg = str(exc)
        if "23505" in err_msg or "duplicate key" in err_msg.lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El correo electrónico o matrícula ya está registrado en otro usuario."
            )
        logger.exception("Error interno al actualizar usuario %s: %s", clean_id, exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error interno al actualizar el usuario: {exc}")

@router.patch("/prestamos/{loan_id}")
async def patch_prestamo(
    loan_id: str,
    payload: Dict[str, Any],
    admin: Dict[str, Any] = Depends(require_admin)
):
    """
    Actualiza el estado de un préstamo en Supabase (ej. renovar, marcar devuelto).
    Requiere rol administrativo.
    """
    clean_id = str(loan_id).strip()
    if not clean_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ID de préstamo inválido.")
    try:
        result = await supabase_service.update_loan(clean_id, payload)
        if result.get("status") == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No se encontró el préstamo con ID {clean_id}.")
        invalidate_siabuc_cache()
        invalidate_data_cache("libros", "prestamos")
        return {"updated": True, "id": clean_id, "data": result.get("data")}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Error interno al actualizar el préstamo.")

# ==============================================================================
# ENDPOINTS DE SOLICITUDES DE PRÉSTAMO (ALUMNOS Y ADMINISTRADORES)
# ==============================================================================

async def _fetch_solicitudes_admin_raw() -> List[Dict[str, Any]]:
    cached = get_cached_data("solicitudes_admin")
    if cached is not None:
        return cached
    url = (
        f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo?select="
        "id,folio,usuario_id,libro_id,fecha_solicitud,fecha_sugerida,lugar_recogida,estado,notas,atendido_por_id,fecha_atencion,"
        "usuarios:usuarios!solicitudes_prestamo_usuario_id_fkey(id,nombre_completo,email,matricula_o_nomina,carreras(nombre)),"
        "libros(id,titulo,isbn,portada_url,libro_autores(autores(nombre)))"
        "&order=fecha_solicitud.desc"
    )
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"
    }
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url, headers=headers)
        if resp.status_code in (400, 404):
            fb = await client.get(
                f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo?select=*&order=fecha_solicitud.desc",
                headers=headers,
            )
            data = fb.json() if fb.is_success else []
        elif not resp.is_success:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error Supabase: {resp.text}")
        else:
            data = resp.json()
    set_cached_data("solicitudes_admin", data)
    return data


@router.get("/solicitudes")
async def get_solicitudes(current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Obtiene las solicitudes de préstamo con caché en memoria.
    - Administrador: obtiene todas las solicitudes registradas con datos de usuario y libro.
    - Lector / Alumno: obtiene únicamente sus propias solicitudes.
    """
    user_id = str(current_user.get("id") or "").strip()
    user_rol = str(current_user.get("rol") or "").lower()
    user_kind = str(current_user.get("kind") or "").upper()
    is_admin = user_rol in ["admin", "personal"] or user_kind in ["ADMINISTRATIVE", "ADMIN"]

    if is_admin:
        try:
            return await _fetch_solicitudes_admin_raw()
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

    user_cache_key = f"solicitudes_user:{user_id}"
    cached = get_cached_data(user_cache_key)
    if cached is not None:
        return cached

    url = (
        f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo?select="
        "id,folio,usuario_id,libro_id,fecha_solicitud,fecha_sugerida,lugar_recogida,estado,notas,atendido_por_id,fecha_atencion,"
        "usuarios:usuarios!solicitudes_prestamo_usuario_id_fkey(id,nombre_completo,email,matricula_o_nomina,carreras(nombre)),"
        "libros(id,titulo,isbn,portada_url,libro_autores(autores(nombre)))"
        f"&order=fecha_solicitud.desc&usuario_id=eq.{user_id}"
    )
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 404 or resp.status_code == 400:
                fallback_url = f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo?select=*&order=fecha_solicitud.desc&usuario_id=eq.{user_id}"
                fb_resp = await client.get(fallback_url, headers=headers)
                data = fb_resp.json() if fb_resp.is_success else []
            elif not resp.is_success:
                raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error Supabase: {resp.text}")
            else:
                data = resp.json()
            set_cached_data(user_cache_key, data, 30.0)
            return data
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

@router.post("/solicitudes")
async def create_solicitud(
    payload: Dict[str, Any],
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Crea una nueva solicitud de préstamo en Supabase.
    Cualquier alumno o usuario autenticado puede solicitar un libro.
    """
    user_id = str(current_user.get("id") or "").strip()
    libro_id = str(payload.get("libro_id") or payload.get("bookId") or "").strip()
    if not libro_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ID de libro requerido.")

    # Generar folio correlativo simple con timestamp
    import time
    folio = f"SOL-{int(time.time())}"[-12:]

    record = {
        "folio": folio,
        "usuario_id": user_id,
        "libro_id": libro_id,
        "fecha_sugerida": payload.get("fecha_sugerida") or payload.get("suggestedDate"),
        "lugar_recogida": payload.get("lugar_recogida") or payload.get("pickupLocation") or "Mostrador Principal",
        "notas": payload.get("notas") or payload.get("notes") or "",
        "estado": "PENDING"
    }

    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Prefer": "return=representation"
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo",
            headers=headers,
            json=record
        )
        if not resp.is_success:
            # Retorna el error descriptivo o fallback
            return {"success": False, "folio": folio, "message": "Solicitud recibida (modo contingencia)."}
        created = resp.json()
        invalidate_data_cache("solicitudes")
        invalidate_siabuc_cache()
        return {"success": True, "data": created[0] if created else record}

@router.patch("/solicitudes/{solicitud_id}")
async def patch_solicitud(
    solicitud_id: str,
    payload: Dict[str, Any],
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Actualiza el estado de una solicitud (Aprobada, Rechazada o Cancelada).
    - Admins pueden aprobar o rechazar.
    - Alumnos pueden cancelar sus propias solicitudes pendientes.
    """
    clean_id = str(solicitud_id).strip()
    user_id = str(current_user.get("id") or "").strip()
    user_rol = str(current_user.get("rol") or "").lower()
    is_admin = user_rol in ["admin", "personal"]

    nuevo_estado = payload.get("estado") or payload.get("status")
    if not nuevo_estado:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Estado requerido.")

    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Prefer": "return=representation"
    }

    update_payload: Dict[str, Any] = {"estado": nuevo_estado}
    if is_admin:
        update_payload["atendido_por_id"] = user_id
        update_payload["fecha_atencion"] = datetime.now(timezone.utc).isoformat()
    if "notas" in payload:
        update_payload["notas"] = payload["notas"]

    url = f"{settings.SUPABASE_URL}/rest/v1/solicitudes_prestamo?id=eq.{clean_id}"
    if not is_admin:
        url += f"&usuario_id=eq.{user_id}"

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.patch(url, headers=headers, json=update_payload)
        if not resp.is_success:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Error al actualizar la solicitud.")
        invalidate_data_cache("solicitudes")
        invalidate_siabuc_cache()
        return {"updated": True, "id": clean_id, "data": resp.json()}


@router.post("/usuarios/{user_id}/password-reset")
async def admin_reset_user_password(
    user_id: str,
    current_user: Dict[str, Any] = Depends(require_admin),
):
    """
    El administrador restablece la contraseña de otro usuario.
    - Genera una contraseña temporal aleatoria (~16 chars, URL-safe).
    - La hashea con bcrypt y actualiza el registro en Supabase.
    - Devuelve la contraseña temporal UNA sola vez. No se registra en logs.
    - El admin no puede restablecer su propia contraseña por esta vía.
    """
    clean_id = str(user_id).strip()
    admin_id = str(current_user.get("id") or "").strip()
    if admin_id == clean_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No puedes restablecer tu propia contraseña por esta vía. Usa 'Cambiar contraseña'.",
        )

    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }

    get_url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?id=eq.{clean_id}&select=id,estado"
    async with httpx.AsyncClient(timeout=10.0) as client:
        get_resp = await client.get(get_url, headers=headers)
        rows = get_resp.json() if get_resp.is_success else []
        if not rows:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")

        temp_password = secrets.token_urlsafe(12)
        if bcrypt:
            salt = bcrypt.gensalt(rounds=10)
            new_hash = bcrypt.hashpw(temp_password.encode("utf-8"), salt).decode("utf-8")
        else:
            new_hash = f"plain:{temp_password}"

        patch_url = f"{settings.SUPABASE_URL}/rest/v1/usuarios?id=eq.{clean_id}"
        patch_resp = await client.patch(patch_url, headers=headers, json={"password_hash": new_hash})
        if not patch_resp.is_success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Error al actualizar la contraseña en la base de datos.",
            )

    _reset_requests.pop(clean_id, None)
    return {"temp_password": temp_password}


# ==============================================================================
# DASHBOARD SNAPSHOT COMPACTO (EVITA DESCARGAR 4 TABLAS COMPLETAS AL CLIENTE)
# ==============================================================================

_DASHBOARD_MONTH_NAMES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
_DEWEY_DASHBOARD_LABELS = {
    "0": "000 — Ciencias de las Computadoras, Información y Obras Generales",
    "1": "100 — Filosofía y Psicología",
    "2": "200 — Religión",
    "3": "300 — Ciencias Sociales",
    "4": "400 — Lenguas",
    "5": "500 — Ciencias",
    "6": "600 — Tecnología",
    "7": "700 — Artes y Recreación",
    "8": "800 — Literatura",
    "9": "900 — Historia y Geografía",
}


def _classify_book_dashboard(book: Dict[str, Any]) -> str:
    dewey = str(book.get("clasificacion_dewey") or "").strip()
    if dewey and dewey[0].isdigit():
        lbl = _DEWEY_DASHBOARD_LABELS.get(dewey[0])
        if lbl:
            return lbl

    libro_temas = book.get("libro_temas")
    if isinstance(libro_temas, list):
        for lt in libro_temas:
            if not isinstance(lt, dict):
                continue
            tema = lt.get("temas") if isinstance(lt.get("temas"), dict) else {}
            codigo = str(tema.get("codigo") or "").strip()
            if codigo and codigo[0].isdigit() and codigo[0] in _DEWEY_DASHBOARD_LABELS:
                return _DEWEY_DASHBOARD_LABELS[codigo[0]]
            nombre = str(tema.get("nombre") or lt.get("nombre") or "").strip()
            if nombre and nombre[0].isdigit() and nombre[0] in _DEWEY_DASHBOARD_LABELS:
                return _DEWEY_DASHBOARD_LABELS[nombre[0]]

    title = str(book.get("titulo") or "").lower()
    if any(w in title for w in ("prince", "principito", "quijote", "soledad", "poema")):
        return _DEWEY_DASHBOARD_LABELS["8"]
    if any(w in title for w in ("historia", "geografía", "guerra")):
        return _DEWEY_DASHBOARD_LABELS["9"]
    return _DEWEY_DASHBOARD_LABELS["0"]


def _fmt_spanish_date(iso_val: Optional[str]) -> str:
    if not iso_val:
        return "—"
    try:
        dt = datetime.fromisoformat(str(iso_val).replace("Z", "+00:00"))
        return f"{dt.day:02d} {_DASHBOARD_MONTH_NAMES[dt.month - 1]} {dt.year}"
    except Exception:
        return "—"


async def _build_dashboard_snapshot() -> Dict[str, Any]:
    """Construye el snapshot compacto del Dashboard usando consulta ligera si el catálogo no está en caché."""
    start_epoch = _dashboard_cache_epoch

    async def _get_libros_for_snapshot():
        c = get_cached_data("libros")
        if c is not None:
            return c
        return await supabase_service.get_catalog_for_dashboard()

    async def _get_prestamos():
        c = get_cached_data("prestamos")
        if c is not None:
            return c
        data = await supabase_service.get_loans()
        set_cached_data("prestamos", data)
        return data

    async def _get_usuarios():
        c = get_cached_data("usuarios")
        if c is not None:
            return c
        data = await supabase_service.get_users()
        set_cached_data("usuarios", data)
        return data

    libros, prestamos, usuarios, solicitudes = await asyncio.gather(
        _get_libros_for_snapshot(),
        _get_prestamos(),
        _get_usuarios(),
        _fetch_solicitudes_admin_raw(),
    )

    total_solicitudes = len(solicitudes)
    pending_solicitudes = sum(
        1 for s in solicitudes
        if str(s.get("status") or s.get("estado") or "").upper() in ("PENDING", "PENDIENTE")
    )

    total_books = len(libros)
    total_ejemplares = 0
    disponibles_ejemplares = 0
    exhausted_books = 0
    category_counts: Dict[str, int] = {}

    for b in libros:
        ej_list = b.get("ejemplares") if isinstance(b.get("ejemplares"), list) else []
        b_total = len(ej_list)
        b_disp = sum(1 for e in ej_list if isinstance(e, dict) and e.get("estado") == "disponible")
        total_ejemplares += b_total
        disponibles_ejemplares += b_disp
        if b_total > 0 and b_disp == 0:
            exhausted_books += 1
        cat_lbl = _classify_book_dashboard(b)
        category_counts[cat_lbl] = category_counts.get(cat_lbl, 0) + 1

    now_utc = datetime.now(timezone.utc)
    now_local = datetime.now()
    current_year = now_local.year
    in_48_hours_ts = now_utc.timestamp() + 48 * 3600

    active_loans = 0
    overdue_loans = 0
    due_soon_loans = 0
    monthly_counts = {m: 0 for m in _DASHBOARD_MONTH_NAMES}
    prestamos_with_sort: List[tuple[float, Dict[str, Any]]] = []

    for p in prestamos:
        estado = str(p.get("estado") or "").lower()
        is_returned = estado == "devuelto" or bool(p.get("fecha_devolucion_real"))
        due_iso = p.get("fecha_limite_devolucion")
        due_dt: Optional[datetime] = None
        if due_iso:
            try:
                due_dt = datetime.fromisoformat(str(due_iso).replace("Z", "+00:00"))
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=timezone.utc)
            except Exception:
                due_dt = None

        is_overdue = not is_returned and (estado == "vencido" or (due_dt is not None and due_dt < now_utc))
        if not is_returned:
            active_loans += 1
            if is_overdue:
                overdue_loans += 1
            elif due_dt is not None and now_utc.timestamp() <= due_dt.timestamp() <= in_48_hours_ts:
                due_soon_loans += 1

        fp = p.get("fecha_prestamo")
        if fp:
            try:
                fp_dt = datetime.fromisoformat(str(fp).replace("Z", "+00:00"))
                if fp_dt.year == current_year:
                    m_name = _DASHBOARD_MONTH_NAMES[fp_dt.month - 1]
                    monthly_counts[m_name] += 1
            except Exception:
                pass

        sort_iso = p.get("fecha_devolucion_real") or fp
        sort_ts = 0.0
        if sort_iso:
            try:
                s_dt = datetime.fromisoformat(str(sort_iso).replace("Z", "+00:00"))
                if s_dt.tzinfo is None:
                    s_dt = s_dt.replace(tzinfo=timezone.utc)
                sort_ts = s_dt.timestamp()
            except Exception:
                pass
        prestamos_with_sort.append((sort_ts, p))

    prestamos_with_sort.sort(key=lambda item: item[0], reverse=True)

    recent_activities = []
    for idx, (_, p) in enumerate(prestamos_with_sort[:8]):
        estado = str(p.get("estado") or "").lower()
        is_returned = estado == "devuelto" or bool(p.get("fecha_devolucion_real"))
        due_iso = p.get("fecha_limite_devolucion")
        due_dt = None
        if due_iso:
            try:
                due_dt = datetime.fromisoformat(str(due_iso).replace("Z", "+00:00"))
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=timezone.utc)
            except Exception:
                due_dt = None
        is_overdue = not is_returned and (estado == "vencido" or (due_dt is not None and due_dt < now_utc))
        status_lbl = "Devuelto" if is_returned else ("Vencido" if is_overdue else "Activo")

        u = p.get("usuarios") if isinstance(p.get("usuarios"), dict) else {}
        inst = p.get("instituciones_convenio") if isinstance(p.get("instituciones_convenio"), dict) else {}
        if u.get("nombre_completo"):
            user_name = u["nombre_completo"]
        elif inst.get("nombre"):
            user_name = f"{inst['nombre']} ({inst['nombre_biblioteca']})" if inst.get("nombre_biblioteca") else inst["nombre"]
        elif p.get("responsable_externo_nombre"):
            user_name = p["responsable_externo_nombre"]
        else:
            user_name = "Usuario"

        ej = p.get("ejemplares") if isinstance(p.get("ejemplares"), dict) else {}
        lb = ej.get("libros") if isinstance(ej.get("libros"), dict) else {}
        book_title = lb.get("titulo") or "Recurso bibliográfico"

        recent_activities.append({
            "id": p.get("id") or f"act-real-{idx}",
            "type": "Devolución" if is_returned else "Préstamo",
            "user": user_name,
            "resource": book_title,
            "date": _fmt_spanish_date(p.get("fecha_devolucion_real") or p.get("fecha_prestamo")),
            "status": status_lbl,
        })

    alerts = []
    if overdue_loans > 0:
        alerts.append({
            "id": "alert-overdue",
            "title": "Préstamos vencidos",
            "text": f"Hay {overdue_loans} préstamo(s) con fecha vencida que requieren devolución inmediata.",
            "type": "error",
            "actionUrl": "/admin/returns?status=OVERDUE",
            "actionText": "Ir a Devoluciones",
        })
    if due_soon_loans > 0:
        alerts.append({
            "id": "alert-due-soon",
            "title": "Próximos a vencer",
            "text": f"{due_soon_loans} préstamo(s) vencerán dentro de las próximas 48 horas.",
            "type": "warning",
            "actionUrl": "/admin/loans?status=DUE_SOON",
            "actionText": "Ver Préstamos",
        })
    if exhausted_books > 0:
        alerts.append({
            "id": "alert-exhausted",
            "title": "Ejemplares agotados",
            "text": f"{exhausted_books} libro(s) tienen todos sus ejemplares prestados actualmente.",
            "type": "warning",
            "actionUrl": "/admin/catalog?status=LOANED",
            "actionText": "Ver Catálogo",
        })
    if not alerts:
        alerts.append({
            "id": "alert-ok",
            "title": "Todo en orden",
            "text": "No hay préstamos vencidos ni alertas pendientes en el acervo.",
            "type": "success",
        })

    student_count = teacher_count = admin_count = graduate_count = external_count = 0
    for u in usuarios:
        if str(u.get("estado") or "").lower() != "activo":
            continue
        rol = str(u.get("rol") or "").lower()
        dep = str(u.get("dependencia_o_area") or u.get("carrera_o_dependencia") or "").lower()
        if rol in ("admin", "personal"):
            admin_count += 1
        elif any(w in dep for w in ("docente", "profesor", "maestro")):
            teacher_count += 1
        elif "egresado" in dep:
            graduate_count += 1
        elif "externo" in dep:
            external_count += 1
        else:
            student_count += 1

    active_total = student_count + teacher_count + admin_count + graduate_count + external_count
    def _pct(cnt: int) -> float:
        return round((cnt / active_total) * 1000) / 10 if active_total > 0 else 0.0

    snapshot = {
        "metrics": [
            {
                "id": "metric-books",
                "title": "TOTAL DE LIBROS",
                "value": total_books,
                "trend": f"{disponibles_ejemplares} disponibles / {total_ejemplares} totales",
                "trendType": "neutral",
                "iconType": "book",
                "accentColor": "#1E3A5F",
                "badgeBgColor": "#EFF6FF",
                "navigateTo": "/admin/catalog",
            },
            {
                "id": "metric-active-loans",
                "title": "PRÉSTAMOS ACTIVOS",
                "value": active_loans,
                "trend": f"{active_loans} en circulación",
                "trendType": "neutral",
                "iconType": "book-open",
                "accentColor": "#27AE60",
                "badgeBgColor": "#DDF5E7",
                "navigateTo": "/admin/loans",
            },
            {
                "id": "metric-overdue",
                "title": "PRÉSTAMOS VENCIDOS",
                "value": overdue_loans,
                "trend": f"{overdue_loans} requieren atención" if overdue_loans > 0 else "Sin adeudos pendientes",
                "trendType": "negative" if overdue_loans > 0 else "positive",
                "iconType": "clock",
                "accentColor": "#EB5757",
                "badgeBgColor": "#FDE2E2",
                "navigateTo": "/admin/returns",
            },
            {
                "id": "metric-requests",
                "title": "SOLICITUDES",
                "value": total_solicitudes,
                "trend": f"{pending_solicitudes} por revisar" if pending_solicitudes > 0 else f"{total_solicitudes} registradas",
                "trendType": "positive" if pending_solicitudes > 0 else "neutral",
                "iconType": "inbox",
                "accentColor": "#D97706",
                "badgeBgColor": "#FEF3C7",
                "navigateTo": "/admin/solicitudes",
            },
        ],
        "monthlyLoans": [{"month": m, "loans": monthly_counts[m]} for m in _DASHBOARD_MONTH_NAMES],
        "categoryConsults": sorted(
            [{"category": k, "count": v} for k, v in category_counts.items()],
            key=lambda x: x["count"],
            reverse=True,
        ),
        "activeUsersByType": [
            {"id": "STUDENT", "label": "Alumnos", "count": student_count, "percentage": _pct(student_count), "color": "#7C3AED", "bgLight": "#F5F3FF"},
            {"id": "TEACHER", "label": "Docentes", "count": teacher_count, "percentage": _pct(teacher_count), "color": "#4F46E5", "bgLight": "#EEF2FF"},
            {"id": "ADMINISTRATIVE", "label": "Administrativos", "count": admin_count, "percentage": _pct(admin_count), "color": "#0284C7", "bgLight": "#E0F2FE"},
            {"id": "GRADUATE", "label": "Egresados", "count": graduate_count, "percentage": _pct(graduate_count), "color": "#059669", "bgLight": "#ECFDF5"},
            {"id": "EXTERNAL", "label": "Externos", "count": external_count, "percentage": _pct(external_count), "color": "#D97706", "bgLight": "#FEF3C7"},
        ],
        "recentActivities": recent_activities,
        "alerts": alerts,
        "lastSyncTime": f"hoy, {now_local.hour:02d}:{now_local.minute:02d} hrs",
    }
    if _dashboard_cache_epoch == start_epoch:
        set_cached_data("dashboard_snapshot", snapshot, ttl=DATA_CACHE_TTL, stale_ttl=DASHBOARD_STALE_TTL)
    return snapshot


async def _get_or_compute_dashboard_snapshot() -> Dict[str, Any]:
    """Singleflight: evita que múltiples peticiones simultáneas consulten Supabase en frío."""
    global _inflight_snapshot_task
    epoch_at_call = _dashboard_cache_epoch
    task = _inflight_snapshot_task
    if task is None or task.done():
        task = asyncio.create_task(_build_dashboard_snapshot())
        _inflight_snapshot_task = task

    try:
        result = await asyncio.shield(task)
    finally:
        if _inflight_snapshot_task is task and task.done():
            _inflight_snapshot_task = None

    if _dashboard_cache_epoch != epoch_at_call:
        return await _get_or_compute_dashboard_snapshot()
    return result


async def warmup_dashboard_cache() -> None:
    """Precalienta el snapshot del Dashboard y catálogos base en segundo plano al iniciar."""
    try:
        await _get_or_compute_dashboard_snapshot()
        logger.info("[Warmup] Caché de Dashboard precalentado exitosamente.")
    except Exception as exc:
        logger.debug(f"[Warmup] Precalentamiento omitido o diferido: {exc}")


@router.get("/dashboard-snapshot")
async def get_dashboard_snapshot(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """
    Calcula y retorna el snapshot compacto del Dashboard en el servidor (~10 KB),
    usando SWR (sirve caché reciente al instante y refresca en segundo plano) y singleflight.
    """
    now = time.time()
    entry = _data_cache.get("dashboard_snapshot")
    if entry and entry.get("data") is not None:
        if now < entry.get("expires_at", 0.0):
            return entry["data"]
        if now < entry.get("stale_until", 0.0):
            if _inflight_snapshot_task is None or _inflight_snapshot_task.done():
                asyncio.create_task(_get_or_compute_dashboard_snapshot())
            return entry["data"]

    return await _get_or_compute_dashboard_snapshot()
