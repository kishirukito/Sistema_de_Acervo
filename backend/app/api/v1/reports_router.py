from fastapi import APIRouter, HTTPException, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel
import httpx
import asyncio
import time
import re
from app.core.config import settings
from app.core.security import require_admin
from app.services.report_builder import (
    build_report_model,
    paginate_report_model,
    invalidate_report_model_cache,
    REPORT_CATALOG,
)
from app.services.report_exporters import export_report_to_xlsx, export_report_to_pdf
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

router = APIRouter(prefix="/reports", tags=["Estadísticas SIABUC"])

# ==============================================================================
# CACHÉ EN MEMORIA PARA REPORTES SIABUC (TTL 60 SEGUNDOS)
# ==============================================================================
_siabuc_cache: Dict[str, Dict[str, Any]] = {}
_siabuc_section_cache: Dict[str, Dict[str, Any]] = {}
_last_overdue_sync_ts: float = 0.0

def invalidate_siabuc_cache():
    """Invalida inmediatamente la caché de estadísticas SIABUC y modelos de reporte."""
    _siabuc_cache.clear()
    _siabuc_section_cache.clear()
    invalidate_report_model_cache()

DEWEY_LABELS = {
    "000": "000 Obras Generales y Computación",
    "100": "100 Filosofía y Psicología",
    "200": "200 Religión",
    "300": "300 Ciencias Sociales",
    "400": "400 Lenguas",
    "500": "500 Ciencias Puras",
    "600": "600 Tecnología y Ciencias Aplicadas",
    "700": "700 Artes y Recreación",
    "800": "800 Literatura",
    "900": "900 Historia y Geografía",
    "Otro": "Otras Clasificaciones"
}

def get_dewey_group(dewey_str: str | None, libro_temas: Optional[List[Dict[str, Any]]] = None) -> str:
    """Clasifica un libro en uno de los 10 grupos principales Dewey (000–900) o Otras Clasificaciones."""
    if dewey_str:
        clean = dewey_str.strip()
        # Quitar prefijos de colección/procedencia como "DO " o "C " antes del número Dewey
        stripped = re.sub(r"^(?:DO|C)\s+", "", clean, flags=re.IGNORECASE)
        if stripped and stripped[0].isdigit():
            hundred = stripped[0] + "00"
            if hundred in DEWEY_LABELS:
                return DEWEY_LABELS[hundred]
        # Códigos literarios con prefijo de país pegado (ej. M861, CO863, COL863, BR869, F846)
        m_lit = re.match(r"^[A-Za-z]{1,4}(\d)\d{2}\b", stripped)
        if m_lit:
            hundred = m_lit.group(1) + "00"
            if hundred in DEWEY_LABELS:
                return DEWEY_LABELS[hundred]

    # Respaldo con categoría Dewey asignada en libro_temas
    if isinstance(libro_temas, list):
        for lt in libro_temas:
            tema = lt.get("temas") if isinstance(lt, dict) else None
            codigo = str(tema.get("codigo") or "").strip() if isinstance(tema, dict) else ""
            if codigo and codigo[0].isdigit():
                hundred = codigo[0] + "00"
                if hundred in DEWEY_LABELS:
                    return DEWEY_LABELS[hundred]

    return DEWEY_LABELS["Otro"]


async def _fetch_all_paginated(
    client: httpx.AsyncClient,
    url: str,
    headers: Dict[str, str],
    batch_size: int = 1000,
) -> List[Dict[str, Any]]:
    """Obtiene todos los registros de PostgREST paginando en lotes de 1000."""
    rows: List[Dict[str, Any]] = []
    offset = 0
    sep = "&" if "?" in url else "?"
    while True:
        resp = await client.get(f"{url}{sep}limit={batch_size}&offset={offset}", headers=headers)
        if resp.status_code != 200:
            break
        batch = resp.json()
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < batch_size:
            break
        offset += batch_size
    return rows

# Modelos de entrada para captura de nuevos datos en los reportes
class CreateSancionPayload(BaseModel):
    usuario_id: str
    tipo_sancion: str  # 'multa', 'amonestacion', 'suspension'
    monto_multa: float = 0.0
    estado_pago: str = "pendiente"  # 'pendiente', 'pagado', 'condonado'
    motivo: str

class CreateReservaEspacioPayload(BaseModel):
    usuario_id: str
    espacio_id: int
    inicio: str
    fin: str
    estado: str = "concluida"

class CreateSesionComputoPayload(BaseModel):
    usuario_id: str
    equipo_id: int
    duracion_minutos: int = 60

class UpdateEjemplarEstadoPayload(BaseModel):
    ejemplar_id: str
    estado: str  # 'disponible', 'prestado', 'mantenimiento', 'extraviado', 'baja'
    observaciones: Optional[str] = None


@router.get("/siabuc")
async def get_siabuc_statistics(
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """
    Retorna los 4 bloques estadísticos estándar de SIABUC con datos reales de Supabase
    más el bloque de Resumen Ejecutivo con detección dinámica de préstamos vencidos por fecha.
    Implementa caché en memoria con TTL de 60 segundos por rango de fechas.
    """
    s_date = str(start_date).strip() if isinstance(start_date, str) and start_date.strip() else None
    e_date = str(end_date).strip() if isinstance(end_date, str) and end_date.strip() else None

    cache_key = f"{s_date or ''}_{e_date or ''}"
    now_ts = time.time()
    cached = _siabuc_cache.get(cache_key)
    if cached is not None and now_ts < cached.get("expires_at", 0):
        return cached["data"]

    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        # Sincronizar automáticamente préstamos vencidos en Supabase cuya fecha límite haya expirado
        try:
            now_iso_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            await client.patch(
                f"{settings.SUPABASE_URL}/rest/v1/prestamos?estado=eq.activo&fecha_limite_devolucion=lte.{now_iso_utc}&fecha_devolucion_real=is.null",
                json={"estado": "vencido"},
                headers=headers
            )
        except Exception as e:
            print("Auto-update overdue loans notice:", e)

        reqs = [
            client.get(
                f"{settings.SUPABASE_URL}/rest/v1/prestamos?select=*,tipos_prestamo(id,clave,nombre),usuarios:usuarios!prestamos_usuario_id_fkey(id,nombre_completo,email,matricula_o_nomina,telefono,dependencia_o_area,carrera_id,tipo_usuario_id,tipos_usuario(nombre),carreras(id,nivel,nombre)),instituciones_convenio(id,nombre,nombre_biblioteca),autorizado_por:usuarios!prestamos_autorizado_por_id_fkey(id,nombre_completo),ejemplares(id,estado,codigo_inventario,libros(id,titulo,clasificacion_dewey))&order=fecha_prestamo.desc",
                headers=headers
            ),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/sanciones_multas?select=*,usuarios(id,nombre_completo,email,matricula_o_nomina,telefono,carreras(nombre)),prestamos(id,fecha_prestamo,fecha_limite_devolucion,ejemplares(codigo_inventario,libros(titulo)))&order=created_at.desc", headers=headers),
            _fetch_all_paginated(
                client,
                f"{settings.SUPABASE_URL}/rest/v1/libros?select=id,titulo,anio_publicacion,creado_por_id,clasificacion_dewey,created_at,usuarios:usuarios!libros_creado_por_id_fkey(nombre_completo),libro_temas(temas(codigo))&order=created_at.desc,id.asc",
                headers,
            ),
            _fetch_all_paginated(
                client,
                f"{settings.SUPABASE_URL}/rest/v1/ejemplares?select=id,libro_id,codigo_inventario,estado,ubicacion_estante,observaciones,created_at,libros(id,titulo,isbn,clasificacion_dewey)&order=codigo_inventario.asc,id.asc",
                headers,
            ),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/espacios_biblioteca?select=*&order=id.asc", headers=headers),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/reservas_espacios?select=*,espacios_biblioteca(nombre,tipo),usuarios(nombre_completo)&order=created_at.desc", headers=headers),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/equipos_computo?select=*&order=id.asc", headers=headers),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/sesiones_computo?select=*,equipos_computo(codigo),usuarios(nombre_completo)&order=created_at.desc", headers=headers),
            client.get(f"{settings.SUPABASE_URL}/rest/v1/usuarios?select=id,nombre_completo,email&order=nombre_completo.asc", headers=headers)
        ]
        
        responses = await asyncio.gather(*reqs)
        
        prestamos = responses[0].json() if responses[0].status_code == 200 else []
        sanciones = responses[1].json() if responses[1].status_code == 200 else []
        libros = responses[2]
        ejemplares = responses[3]
        espacios = responses[4].json() if responses[4].status_code == 200 else []
        reservas = responses[5].json() if responses[5].status_code == 200 else []
        equipos = responses[6].json() if responses[6].status_code == 200 else []
        sesiones_computo = responses[7].json() if responses[7].status_code == 200 else []
        usuarios = responses[8].json() if responses[8].status_code == 200 else []

    # Filtrar por fechas si se especificaron
    if s_date or e_date:
        def _in_date_bounds(val: Optional[str]) -> bool:
            if not val:
                return False
            d = str(val)[:10]
            if s_date and d < s_date:
                return False
            if e_date and d > e_date:
                return False
            return True

        prestamos = [p for p in prestamos if _in_date_bounds(p.get("fecha_prestamo"))]
        sanciones = [s for s in sanciones if _in_date_bounds(s.get("created_at"))]
        reservas = [r for r in reservas if _in_date_bounds(r.get("created_at") or r.get("inicio"))]
        sesiones_computo = [sc for sc in sesiones_computo if _in_date_bounds(sc.get("created_at"))]

    # 1. BLOQUE: CIRCULACIÓN & EVALUACIÓN DINÁMICA DE ESTADOS
    prestamos_por_tipo = {}
    prestamos_por_carrera = {}
    frecuencia_libros = {}
    renovaciones_totales = 0
    prestamos_sala = 0
    prestamos_domicilio = 0
    activos_count = 0
    devueltos_count = 0
    vencidos_count = 0

    now_ref = datetime.now(timezone.utc)

    for p in prestamos:
        # Evaluar estado dinámicamente si la fecha límite ya venció
        devuelto = p.get("estado") == "devuelto" or bool(p.get("fecha_devolucion_real"))
        due_iso = p.get("fecha_limite_devolucion")
        es_vencido = p.get("estado") == "vencido"
        dias_retraso = 0

        if not devuelto and due_iso:
            try:
                due_dt = datetime.fromisoformat(due_iso.replace("Z", "+00:00"))
                # Si due_dt no tiene tzinfo, asignamos utc
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=timezone.utc)
                if now_ref >= due_dt:
                    es_vencido = True
                    diff_seconds = (now_ref - due_dt).total_seconds()
                    dias_retraso = max(0, int(diff_seconds // 86400))
            except Exception:
                pass

        if devuelto:
            devueltos_count += 1
            p["_estado_calculado"] = "devuelto"
        elif es_vencido:
            vencidos_count += 1
            p["_estado_calculado"] = "vencido"
            p["_dias_retraso"] = dias_retraso
        else:
            activos_count += 1
            p["_estado_calculado"] = "activo"

        # Tipo de usuario
        t_nombre = (p.get("usuarios") or {}).get("tipos_usuario", {}).get("nombre") if isinstance(p.get("usuarios"), dict) else None
        if not t_nombre:
            if p.get("instituciones_convenio"):
                t_nombre = "Préstamo Interbibliotecario (Convenio)"
            else:
                t_nombre = "Estudiante / Lector Regular"
        prestamos_por_tipo[t_nombre] = prestamos_por_tipo.get(t_nombre, 0) + 1

        # Carrera o dependencia / Institución
        carrera_obj = (p.get("usuarios") or {}).get("carreras") if isinstance(p.get("usuarios"), dict) else None
        carrera = carrera_obj.get("nombre") if isinstance(carrera_obj, dict) else None
        if not carrera and isinstance(p.get("usuarios"), dict):
            carrera = p.get("usuarios").get("dependencia_o_area")
        if not carrera and p.get("instituciones_convenio"):
            carrera = (p.get("instituciones_convenio") or {}).get("nombre") or "Institución Externa en Convenio"
        carrera = carrera or "General / Sin especificar"
        prestamos_por_carrera[carrera] = prestamos_por_carrera.get(carrera, 0) + 1

        # Modalidad y renovaciones
        tipo_info = p.get("tipos_prestamo") if isinstance(p.get("tipos_prestamo"), dict) else {}
        tipo_clave = tipo_info.get("clave") or p.get("tipo_prestamo") or "domicilio"

        if tipo_clave == "sala":
            prestamos_sala += 1
        elif tipo_clave == "interbibliotecario":
            # Contabilizamos en métricas
            prestamos_domicilio += 1
        else:
            prestamos_domicilio += 1
        renovaciones_totales += (p.get("renovaciones_count") or 0)

        # Frecuencia de uso del acervo
        ej = p.get("ejemplares") or {}
        lb = ej.get("libros") or {} if isinstance(ej, dict) else {}
        titulo = lb.get("titulo") if isinstance(lb, dict) else None
        if not titulo:
            titulo = f"Material Ejemplar #{p.get('ejemplar_id', 'N/A')}"
        frecuencia_libros[titulo] = frecuencia_libros.get(titulo, 0) + 1

    # Ordenar libros más solicitados
    ranking_acervo = sorted(
        [{"titulo": k, "solicitudes": v} for k, v in frecuencia_libros.items()],
        key=lambda x: x["solicitudes"],
        reverse=True
    )[:10]

    # Sanciones y Multas
    total_multas_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones)
    multas_pendientes_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones if s.get("estado_pago") == "pendiente")
    multas_recaudadas_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones if s.get("estado_pago") == "pagado")
    usuarios_sancionados_count = len(set(s.get("usuario_id") for s in sanciones if s.get("usuario_id")))
    
    sanciones_por_tipo = {}
    for s in sanciones:
        st = s.get("tipo_sancion") or "multa"
        sanciones_por_tipo[st] = sanciones_por_tipo.get(st, 0) + 1

    # 2. BLOQUE: PROCESOS TÉCNICOS (Catalogación y Altas)
    catalogadores = {}
    altas_por_anio = {}
    for l in libros:
        u_info = l.get("usuarios")
        cat_nombre = u_info.get("nombre_completo") if isinstance(u_info, dict) else None
        cat_nombre = cat_nombre or "Administrador General"
        catalogadores[cat_nombre] = catalogadores.get(cat_nombre, 0) + 1

        created = l.get("created_at")
        anio = "2026"
        if created:
            try:
                anio = str(datetime.fromisoformat(created.replace("Z", "+00:00")).year)
            except Exception:
                anio = "2026"
        altas_por_anio[anio] = altas_por_anio.get(anio, 0) + 1

    # 3. BLOQUE: INVENTARIO Y EXISTENCIAS
    ejemplares_estados = {}
    for ej in ejemplares:
        est = ej.get("estado") or "disponible"
        ejemplares_estados[est] = ejemplares_estados.get(est, 0) + 1

    dewey_counts = {v: 0 for v in DEWEY_LABELS.values()}
    for l in libros:
        dewey_grp = get_dewey_group(l.get("clasificacion_dewey"), l.get("libro_temas"))
        dewey_counts[dewey_grp] = dewey_counts.get(dewey_grp, 0) + 1

    dewey_stats = [{"clasificacion": k, "cantidad": v} for k, v in dewey_counts.items() if v > 0]
    if not dewey_stats:
        dewey_stats = [{"clasificacion": "000 Obras Generales y Computación", "cantidad": len(libros)}]

    # 4. BLOQUE: SERVICIOS BIBLIOTECARIOS
    espacios_uso = {}
    for r in reservas:
        esp_nombre = (r.get("espacios_biblioteca") or {}).get("nombre") if isinstance(r.get("espacios_biblioteca"), dict) else "Cubículo / Sala"
        esp_nombre = esp_nombre or "Sala de Estudio"
        espacios_uso[esp_nombre] = espacios_uso.get(esp_nombre, 0) + 1

    minutos_computo = sum(int(sc.get("duracion_minutos") or 0) for sc in sesiones_computo)

    # 5. BLOQUE: RESUMEN EJECUTIVO
    nombres_meses = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    now = datetime.now()
    meses_ultimos = []
    for i in range(5, -1, -1):
        target_month_num = now.month - i
        target_year = now.year
        while target_month_num <= 0:
            target_month_num += 12
            target_year -= 1
        meses_ultimos.append((target_year, target_month_num, nombres_meses[target_month_num - 1]))

    tendencia_mensual = []
    for y, m, m_lbl in meses_ultimos:
        cnt = 0
        for p in prestamos:
            fp = p.get("fecha_prestamo")
            if fp:
                try:
                    dt = datetime.fromisoformat(fp.replace("Z", "+00:00"))
                    if dt.year == y and dt.month == m:
                        cnt += 1
                except Exception:
                    pass
        tendencia_mensual.append({
            "month": m_lbl,
            "shortMonth": m_lbl,
            "count": cnt
        })

    # Libros más prestados reales
    libros_top = []
    for idx, (tit, count) in enumerate(sorted(frecuencia_libros.items(), key=lambda x: x[1], reverse=True)[:5]):
        libros_top.append({
            "id": f"top-{idx+1}",
            "title": tit,
            "count": count
        })
    if len(libros_top) == 0:
        for idx, lb in enumerate(libros[:5]):
            libros_top.append({
                "id": f"lib-{idx+1}",
                "title": lb.get("titulo", f"Libro #{idx+1}"),
                "count": 0
            })

    total_prestamos_count = len(prestamos)
    distribucion_estados = [
        {
            "status": "RETURNED",
            "label": "Devueltos",
            "count": devueltos_count,
            "percentage": round((devueltos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#27AE60"
        },
        {
            "status": "ACTIVE",
            "label": "Activos",
            "count": activos_count,
            "percentage": round((activos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#2F80ED"
        },
        {
            "status": "OVERDUE",
            "label": "Vencidos",
            "count": vencidos_count,
            "percentage": round((vencidos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#EB5757"
        }
    ]

    color_palette = ["#2F80ED", "#27AE60", "#F2994A", "#9B51E0", "#EB5757", "#06B6D4"]
    categorias_metrics = []
    for idx, d_stat in enumerate(dewey_stats[:6]):
        categorias_metrics.append({
            "category": d_stat["clasificacion"],
            "count": d_stat["cantidad"],
            "color": color_palette[idx % len(color_palette)]
        })

    avatar_colors = ["#2F80ED", "#27AE60", "#D97706", "#8B5CF6", "#06B6D4", "#EC4899"]
    # Mapear préstamo activo por ejemplar_id
    active_loans_by_ejemplar = {}
    for p in prestamos:
        if p.get("estado") in ["activo", "vencido"] and not p.get("fecha_devolucion_real"):
            ej_id = p.get("ejemplar_id")
            if ej_id:
                active_loans_by_ejemplar[str(ej_id)] = p

    # Detalle de ejemplares no disponibles (prestados, en mantenimiento, extraviados, baja)
    lista_ejemplares_no_disp = []
    for e in ejemplares:
        st = (e.get("estado") or "").lower()
        if st in ["prestado", "mantenimiento", "extraviado", "baja"]:
            lb = e.get("libros") or {}
            p_act = active_loans_by_ejemplar.get(str(e.get("id")))
            u_act = p_act.get("usuarios") if p_act else {}

            dias_retraso_ej = p_act.get("_dias_retraso", 0) if p_act else 0
            u_nombre = u_act.get("nombre_completo") if u_act else ("En mantenimiento" if st == "mantenimiento" else "No asignado")
            u_mat = u_act.get("matricula_o_nomina") if u_act else "N/A"

            lista_ejemplares_no_disp.append({
                "id": str(e.get("id")),
                "codigoInventario": e.get("codigo_inventario") or "N/A",
                "titulo": lb.get("titulo") or "Título no disponible",
                "isbn": lb.get("isbn") or "N/A",
                "dewey": lb.get("clasificacion_dewey") or "N/A",
                "ubicacion": e.get("ubicacion_estante") or "Sin ubicación asignada",
                "estado": st.capitalize(),
                "observaciones": e.get("observaciones") or "En circulación",
                "usuario": u_nombre,
                "matricula": u_mat,
                "fechaPrestamo": p_act.get("fecha_prestamo")[:10] if (p_act and p_act.get("fecha_prestamo")) else "N/A",
                "fechaLimite": p_act.get("fecha_limite_devolucion")[:10] if (p_act and p_act.get("fecha_limite_devolucion")) else "N/A",
                "diasRetraso": dias_retraso_ej
            })

    # Detalle de multas pendientes de cobro
    lista_multas_pendientes = []
    for s in sanciones:
        if (s.get("estado_pago") or "").lower() == "pendiente":
            u = s.get("usuarios") or {}
            c_obj = u.get("carreras") if isinstance(u, dict) else {}
            c_nom = c_obj.get("nombre") if isinstance(c_obj, dict) else None

            # Obtener libro desde el préstamo asociado si existe explícitamente
            p_rel = s.get("prestamos") or {}
            ej_rel = p_rel.get("ejemplares") or {} if isinstance(p_rel, dict) else {}
            lb_rel = ej_rel.get("libros") or {} if isinstance(ej_rel, dict) else {}
            libro_titulo = lb_rel.get("titulo") if isinstance(lb_rel, dict) else None

            # Si no hay préstamo explícito en la sanción, no inventar préstamos posteriores
            if not libro_titulo:
                libro_titulo = "Material bibliográfico (Sanción en caja)"

            created_iso = s.get("created_at") or ""
            dias_retraso_m = 0
            motivo_str = s.get("motivo") or "Retraso en entrega"
            import re
            m_match = re.search(r"(\d+)\s*d[ií]as?", motivo_str, re.IGNORECASE)
            if m_match:
                dias_retraso_m = int(m_match.group(1))
            elif created_iso:
                try:
                    c_dt = datetime.fromisoformat(created_iso.replace("Z", "+00:00"))
                    diff = (now_ref - c_dt).total_seconds()
                    dias_retraso_m = max(1, int(diff // 86400))
                except Exception:
                    dias_retraso_m = 1

            lista_multas_pendientes.append({
                "id": str(s.get("id")),
                "folioSancion": f"SAN-{str(s.get('id', ''))[:8].upper()}",
                "nombre": u.get("nombre_completo") or "Usuario del sistema",
                "matricula": u.get("matricula_o_nomina") or "No disponible",
                "email": u.get("email") or "No disponible",
                "telefono": u.get("telefono") or "No disponible",
                "carrera": c_nom or "General",
                "libro": libro_titulo,
                "motivo": motivo_str,
                "monto": float(s.get("monto_multa") or 0.0),
                "diasRetraso": dias_retraso_m,
                "fechaEmision": created_iso[:10] if created_iso else "N/A",
                "estadoPago": "Pendiente"
            })

    overdue_loans = []
    # Filtrar todos los que se determinaron como vencidos
    prestamos_vencidos_lista = [x for x in prestamos if x.get("_estado_calculado") == "vencido"]

    for idx, p in enumerate(prestamos_vencidos_lista):
        u = p.get("usuarios") or {}
        u_name = u.get("nombre_completo") or "Usuario del sistema"
        initials = "".join([part[0] for part in u_name.split()[:2]]).upper() or "US"
        ej = p.get("ejemplares") or {}
        lb = ej.get("libros") or {} if isinstance(ej, dict) else {}
        b_title = lb.get("titulo") if isinstance(lb, dict) else f"Ejemplar #{p.get('ejemplar_id')}"
        c_obj = u.get("carreras") if isinstance(u, dict) else {}
        c_nom = c_obj.get("nombre") if isinstance(c_obj, dict) else u.get("dependencia_o_area")

        due_iso = p.get("fecha_limite_devolucion") or ""
        days_overdue = p.get("_dias_retraso", 0)

        overdue_loans.append({
            "id": p.get("id"),
            "folio": f"PR-{str(idx + 1).zfill(3)}",
            "userName": u_name,
            "matricula": u.get("matricula_o_nomina") or "No disponible",
            "carrera": c_nom or "No disponible",
            "email": u.get("email") or "No disponible",
            "telefono": u.get("telefono") or "No disponible",
            "userInitials": initials,
            "userAvatarColor": avatar_colors[idx % len(avatar_colors)],
            "bookTitle": b_title,
            "codigoInventario": ej.get("codigo_inventario") or "N/A",
            "fechaPrestamo": p.get("fecha_prestamo")[:10] if p.get("fecha_prestamo") else "N/A",
            "dueDate": due_iso[:10] if due_iso else "Hoy",
            "daysOverdue": days_overdue,
            "status": "OVERDUE"
        })

    result_data = {
        "circulacion": {
            "total_prestamos": total_prestamos_count,
            "prestamos_sala": prestamos_sala,
            "prestamos_domicilio": prestamos_domicilio,
            "renovaciones": renovaciones_totales,
            "prestamos_por_tipo_usuario": [{"tipo": k, "cantidad": v} for k, v in prestamos_por_tipo.items()],
            "prestamos_por_carrera": [{"carrera": k, "cantidad": v} for k, v in prestamos_por_carrera.items()],
            "frecuencia_acervo": ranking_acervo,
            "sanciones": {
                "usuarios_sancionados": usuarios_sancionados_count,
                "total_sanciones": len(sanciones),
                "monto_total": total_multas_monto,
                "monto_pendiente": multas_pendientes_monto,
                "monto_recaudado": multas_recaudadas_monto,
                "por_tipo": [{"tipo": k, "cantidad": v} for k, v in sanciones_por_tipo.items()],
                "detalle": sanciones
            }
        },
        "procesos_tecnicos": {
            "total_titulos": len(libros),
            "total_ejemplares": len(ejemplares),
            "productividad_catalogador": [{"catalogador": k, "fichas_creadas": v} for k, v in catalogadores.items()],
            "altas_por_periodo": [{"periodo": k, "titulos": v} for k, v in altas_por_anio.items()]
        },
        "inventario": {
            "existencias_totales": len(ejemplares),
            "distribucion_estados": [{"estado": k.capitalize(), "cantidad": v} for k, v in ejemplares_estados.items()],
            "existencias_dewey": dewey_stats,
            "perdidos_o_bajas": ejemplares_estados.get("extraviado", 0) + ejemplares_estados.get("baja", 0)
        },
        "servicios": {
            "espacios": {
                "total_espacios": len(espacios),
                "total_reservas": len(reservas),
                "uso_por_espacio": [{"espacio": k, "reservas": v} for k, v in espacios_uso.items()],
                "detalle_reservas": reservas
            },
            "computo": {
                "total_equipos": len(equipos),
                "total_sesiones": len(sesiones_computo),
                "minutos_totales": minutos_computo,
                "horas_totales": round(minutos_computo / 60, 1),
                "detalle_sesiones": sesiones_computo
            }
        },
        "resumen_ejecutivo": {
            "metricas": {
                "totalLoans": total_prestamos_count,
                "totalLoansGrowth": f"{total_prestamos_count} registros totales",
                "activeLoans": activos_count,
                "returnedLoans": devueltos_count,
                "returnedGrowth": f"{devueltos_count} devueltos",
                "overdueLoans": vencidos_count,
                "overdueDifference": "Al día" if vencidos_count == 0 else f"{vencidos_count} con retraso"
            },
            "tendencia_mensual": tendencia_mensual,
            "libros_top": libros_top,
            "distribucion_estados": distribucion_estados,
            "categorias_solicitadas": categorias_metrics,
            "actividad_reciente": overdue_loans,
            "alertas": {
                "ejemplares_no_disponibles": len(lista_ejemplares_no_disp),
                "multas_pendientes": multas_pendientes_monto,
                "prestamos_vencidos": vencidos_count,
                "detalle_ejemplares_no_disponibles": lista_ejemplares_no_disp,
                "detalle_multas_pendientes": lista_multas_pendientes,
                "detalle_prestamos_vencidos": overdue_loans
            }
        },
        "catalogos": {
            "usuarios": [{"id": u.get("id"), "nombre": u.get("nombre_completo"), "email": u.get("email")} for u in usuarios],
            "espacios": [{"id": e.get("id"), "nombre": e.get("nombre"), "tipo": e.get("tipo")} for e in espacios],
            "equipos": [{"id": eq.get("id"), "codigo": eq.get("codigo"), "ubicacion": eq.get("ubicacion_sala")} for eq in equipos],
            "ejemplares": [{"id": ej.get("id"), "codigo": ej.get("codigo_inventario"), "estado": ej.get("estado")} for ej in ejemplares]
        }
    }

    _siabuc_cache[cache_key] = {
        "data": result_data,
        "expires_at": time.time() + 60.0
    }
    return result_data


def _supabase_headers() -> Dict[str, str]:
    return {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
    }


def _normalize_date_bounds(start_date: Optional[str], end_date: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    s_date = str(start_date).strip() if isinstance(start_date, str) and start_date.strip() else None
    e_date = str(end_date).strip() if isinstance(end_date, str) and end_date.strip() else None
    return s_date, e_date


def _append_date_filters(url: str, column: str, s_date: Optional[str], e_date: Optional[str]) -> str:
    params = []
    if s_date:
        params.append(f"{column}=gte.{s_date}T00:00:00")
    if e_date:
        params.append(f"{column}=lte.{e_date}T23:59:59")
    if not params:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{'&'.join(params)}"


async def _sync_overdue_loans_if_needed(client: httpx.AsyncClient, headers: Dict[str, str]) -> None:
    global _last_overdue_sync_ts
    now_ts = time.time()
    if now_ts - _last_overdue_sync_ts < 30.0:
        return
    try:
        now_iso_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        await client.patch(
            f"{settings.SUPABASE_URL}/rest/v1/prestamos?estado=eq.activo&fecha_limite_devolucion=lte.{now_iso_utc}&fecha_devolucion_real=is.null",
            json={"estado": "vencido"},
            headers=headers,
        )
        _last_overdue_sync_ts = now_ts
    except Exception as e:
        print("Auto-update overdue loans notice:", e)


def _evaluate_prestamos_status(prestamos: List[Dict[str, Any]], now_ref: datetime) -> tuple[int, int, int]:
    activos_count = 0
    devueltos_count = 0
    vencidos_count = 0

    for p in prestamos:
        devuelto = p.get("estado") == "devuelto" or bool(p.get("fecha_devolucion_real"))
        due_iso = p.get("fecha_limite_devolucion")
        es_vencido = p.get("estado") == "vencido"
        dias_retraso = 0

        if not devuelto and due_iso:
            try:
                due_dt = datetime.fromisoformat(due_iso.replace("Z", "+00:00"))
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=timezone.utc)
                if now_ref >= due_dt:
                    es_vencido = True
                    diff_seconds = (now_ref - due_dt).total_seconds()
                    dias_retraso = max(0, int(diff_seconds // 86400))
            except Exception:
                pass

        if devuelto:
            devueltos_count += 1
            p["_estado_calculado"] = "devuelto"
        elif es_vencido:
            vencidos_count += 1
            p["_estado_calculado"] = "vencido"
            p["_dias_retraso"] = dias_retraso
        else:
            activos_count += 1
            p["_estado_calculado"] = "activo"

    return activos_count, devueltos_count, vencidos_count


@router.get("/siabuc/resumen")
async def get_siabuc_resumen(
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Retorna únicamente el bloque Resumen Ejecutivo para carga inicial rápida."""
    s_date, e_date = _normalize_date_bounds(start_date, end_date)
    full_cache_key = f"{s_date or ''}_{e_date or ''}"
    now_ts = time.time()

    full_cached = _siabuc_cache.get(full_cache_key)
    if full_cached is not None and now_ts < full_cached.get("expires_at", 0):
        return full_cached["data"]["resumen_ejecutivo"]

    sec_key = f"resumen:{full_cache_key}"
    sec_cached = _siabuc_section_cache.get(sec_key)
    if sec_cached is not None and now_ts < sec_cached.get("expires_at", 0):
        return sec_cached["data"]

    headers = _supabase_headers()
    base = settings.SUPABASE_URL.rstrip("/")

    prestamos_url = _append_date_filters(
        f"{base}/rest/v1/prestamos?select=id,ejemplar_id,estado,fecha_prestamo,fecha_limite_devolucion,fecha_devolucion_real,"
        "usuarios:usuarios!prestamos_usuario_id_fkey(nombre_completo,email,matricula_o_nomina,telefono,dependencia_o_area,carreras(nombre)),"
        "ejemplares(id,codigo_inventario,libros(id,titulo,clasificacion_dewey))&order=fecha_prestamo.desc",
        "fecha_prestamo",
        s_date,
        e_date,
    )
    sanciones_url = _append_date_filters(
        f"{base}/rest/v1/sanciones_multas?select=id,monto_multa,estado_pago,motivo,created_at,"
        "usuarios(nombre_completo,email,matricula_o_nomina,telefono,carreras(nombre)),"
        "prestamos(ejemplares(libros(titulo)))&estado_pago=eq.pendiente&order=created_at.desc",
        "created_at",
        s_date,
        e_date,
    )
    libros_url = (
        f"{base}/rest/v1/libros?select=id,titulo,clasificacion_dewey,libro_temas(temas(codigo))&order=created_at.desc,id.asc"
    )
    ejemplares_no_disp_url = (
        f"{base}/rest/v1/ejemplares?select=id,codigo_inventario,estado,ubicacion_estante,observaciones,"
        "libros(titulo,isbn,clasificacion_dewey)&estado=in.(prestado,mantenimiento,extraviado,baja)&order=codigo_inventario.asc,id.asc"
    )

    async with httpx.AsyncClient(timeout=30.0) as client:
        await _sync_overdue_loans_if_needed(client, headers)
        prestamos, sanciones_pend, libros, ejemplares_no_disp = await asyncio.gather(
            _fetch_all_paginated(client, prestamos_url, headers),
            _fetch_all_paginated(client, sanciones_url, headers),
            _fetch_all_paginated(client, libros_url, headers),
            _fetch_all_paginated(client, ejemplares_no_disp_url, headers),
        )

    now_ref = datetime.now(timezone.utc)
    activos_count, devueltos_count, vencidos_count = _evaluate_prestamos_status(prestamos, now_ref)

    frecuencia_libros: Dict[str, int] = {}
    for p in prestamos:
        ej = p.get("ejemplares") or {}
        lb = ej.get("libros") or {} if isinstance(ej, dict) else {}
        titulo = lb.get("titulo") if isinstance(lb, dict) else None
        if not titulo:
            titulo = f"Material Ejemplar #{p.get('ejemplar_id', 'N/A')}"
        frecuencia_libros[titulo] = frecuencia_libros.get(titulo, 0) + 1

    nombres_meses = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    now = datetime.now()
    meses_ultimos = []
    for i in range(5, -1, -1):
        target_month_num = now.month - i
        target_year = now.year
        while target_month_num <= 0:
            target_month_num += 12
            target_year -= 1
        meses_ultimos.append((target_year, target_month_num, nombres_meses[target_month_num - 1]))

    tendencia_mensual = []
    for y, m, m_lbl in meses_ultimos:
        cnt = 0
        for p in prestamos:
            fp = p.get("fecha_prestamo")
            if fp:
                try:
                    dt = datetime.fromisoformat(fp.replace("Z", "+00:00"))
                    if dt.year == y and dt.month == m:
                        cnt += 1
                except Exception:
                    pass
        tendencia_mensual.append({"month": m_lbl, "shortMonth": m_lbl, "count": cnt})

    libros_top = [
        {"id": f"top-{idx+1}", "title": tit, "count": count}
        for idx, (tit, count) in enumerate(sorted(frecuencia_libros.items(), key=lambda x: x[1], reverse=True)[:5])
    ]
    if not libros_top:
        libros_top = [
            {"id": f"lib-{idx+1}", "title": lb.get("titulo", f"Libro #{idx+1}"), "count": 0}
            for idx, lb in enumerate(libros[:5])
        ]

    total_prestamos_count = len(prestamos)
    distribucion_estados = [
        {
            "status": "RETURNED",
            "label": "Devueltos",
            "count": devueltos_count,
            "percentage": round((devueltos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#27AE60",
        },
        {
            "status": "ACTIVE",
            "label": "Activos",
            "count": activos_count,
            "percentage": round((activos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#2F80ED",
        },
        {
            "status": "OVERDUE",
            "label": "Vencidos",
            "count": vencidos_count,
            "percentage": round((vencidos_count / total_prestamos_count * 100)) if total_prestamos_count > 0 else 0,
            "color": "#EB5757",
        },
    ]

    dewey_counts = {v: 0 for v in DEWEY_LABELS.values()}
    for l in libros:
        dewey_grp = get_dewey_group(l.get("clasificacion_dewey"), l.get("libro_temas"))
        dewey_counts[dewey_grp] = dewey_counts.get(dewey_grp, 0) + 1
    dewey_stats = [{"clasificacion": k, "cantidad": v} for k, v in dewey_counts.items() if v > 0]
    if not dewey_stats:
        dewey_stats = [{"clasificacion": "000 Obras Generales y Computación", "cantidad": len(libros)}]

    color_palette = ["#2F80ED", "#27AE60", "#F2994A", "#9B51E0", "#EB5757", "#06B6D4"]
    categorias_metrics = [
        {"category": d_stat["clasificacion"], "count": d_stat["cantidad"], "color": color_palette[idx % len(color_palette)]}
        for idx, d_stat in enumerate(dewey_stats[:6])
    ]

    active_loans_by_ejemplar = {}
    for p in prestamos:
        if p.get("estado") in ["activo", "vencido"] and not p.get("fecha_devolucion_real"):
            ej_id = p.get("ejemplar_id")
            if ej_id:
                active_loans_by_ejemplar[str(ej_id)] = p

    lista_ejemplares_no_disp = []
    for e in ejemplares_no_disp:
        st = (e.get("estado") or "").lower()
        lb = e.get("libros") or {}
        p_act = active_loans_by_ejemplar.get(str(e.get("id")))
        u_act = p_act.get("usuarios") if p_act else {}
        dias_retraso_ej = p_act.get("_dias_retraso", 0) if p_act else 0
        u_nombre = u_act.get("nombre_completo") if u_act else ("En mantenimiento" if st == "mantenimiento" else "No asignado")
        u_mat = u_act.get("matricula_o_nomina") if u_act else "N/A"
        lista_ejemplares_no_disp.append({
            "id": str(e.get("id")),
            "codigoInventario": e.get("codigo_inventario") or "N/A",
            "titulo": lb.get("titulo") or "Título no disponible",
            "isbn": lb.get("isbn") or "N/A",
            "dewey": lb.get("clasificacion_dewey") or "N/A",
            "ubicacion": e.get("ubicacion_estante") or "Sin ubicación asignada",
            "estado": st.capitalize(),
            "observaciones": e.get("observaciones") or "En circulación",
            "usuario": u_nombre,
            "matricula": u_mat,
            "fechaPrestamo": p_act.get("fecha_prestamo")[:10] if (p_act and p_act.get("fecha_prestamo")) else "N/A",
            "fechaLimite": p_act.get("fecha_limite_devolucion")[:10] if (p_act and p_act.get("fecha_limite_devolucion")) else "N/A",
            "diasRetraso": dias_retraso_ej,
        })

    multas_pendientes_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones_pend)
    lista_multas_pendientes = []
    for s in sanciones_pend:
        u = s.get("usuarios") or {}
        c_obj = u.get("carreras") if isinstance(u, dict) else {}
        c_nom = c_obj.get("nombre") if isinstance(c_obj, dict) else None
        p_rel = s.get("prestamos") or {}
        ej_rel = p_rel.get("ejemplares") or {} if isinstance(p_rel, dict) else {}
        lb_rel = ej_rel.get("libros") or {} if isinstance(ej_rel, dict) else {}
        libro_titulo = lb_rel.get("titulo") if isinstance(lb_rel, dict) else None
        if not libro_titulo:
            libro_titulo = "Material bibliográfico (Sanción en caja)"
        created_iso = s.get("created_at") or ""
        dias_retraso_m = 0
        motivo_str = s.get("motivo") or "Retraso en entrega"
        m_match = re.search(r"(\d+)\s*d[ií]as?", motivo_str, re.IGNORECASE)
        if m_match:
            dias_retraso_m = int(m_match.group(1))
        elif created_iso:
            try:
                c_dt = datetime.fromisoformat(created_iso.replace("Z", "+00:00"))
                diff = (now_ref - c_dt).total_seconds()
                dias_retraso_m = max(1, int(diff // 86400))
            except Exception:
                dias_retraso_m = 1
        lista_multas_pendientes.append({
            "id": str(s.get("id")),
            "folioSancion": f"SAN-{str(s.get('id', ''))[:8].upper()}",
            "nombre": u.get("nombre_completo") or "Usuario del sistema",
            "matricula": u.get("matricula_o_nomina") or "No disponible",
            "email": u.get("email") or "No disponible",
            "telefono": u.get("telefono") or "No disponible",
            "carrera": c_nom or "General",
            "libro": libro_titulo,
            "motivo": motivo_str,
            "monto": float(s.get("monto_multa") or 0.0),
            "diasRetraso": dias_retraso_m,
            "fechaEmision": created_iso[:10] if created_iso else "N/A",
            "estadoPago": "Pendiente",
        })

    avatar_colors = ["#2F80ED", "#27AE60", "#D97706", "#8B5CF6", "#06B6D4", "#EC4899"]
    prestamos_vencidos_lista = [x for x in prestamos if x.get("_estado_calculado") == "vencido"]
    overdue_loans = []
    for idx, p in enumerate(prestamos_vencidos_lista):
        u = p.get("usuarios") or {}
        u_name = u.get("nombre_completo") or "Usuario del sistema"
        initials = "".join([part[0] for part in u_name.split()[:2]]).upper() or "US"
        ej = p.get("ejemplares") or {}
        lb = ej.get("libros") or {} if isinstance(ej, dict) else {}
        b_title = lb.get("titulo") if isinstance(lb, dict) else f"Ejemplar #{p.get('ejemplar_id')}"
        c_obj = u.get("carreras") if isinstance(u, dict) else {}
        c_nom = c_obj.get("nombre") if isinstance(c_obj, dict) else u.get("dependencia_o_area")
        due_iso = p.get("fecha_limite_devolucion") or ""
        overdue_loans.append({
            "id": p.get("id"),
            "folio": f"PR-{str(idx + 1).zfill(3)}",
            "userName": u_name,
            "matricula": u.get("matricula_o_nomina") or "No disponible",
            "carrera": c_nom or "No disponible",
            "email": u.get("email") or "No disponible",
            "telefono": u.get("telefono") or "No disponible",
            "userInitials": initials,
            "userAvatarColor": avatar_colors[idx % len(avatar_colors)],
            "bookTitle": b_title,
            "codigoInventario": ej.get("codigo_inventario") or "N/A",
            "fechaPrestamo": p.get("fecha_prestamo")[:10] if p.get("fecha_prestamo") else "N/A",
            "dueDate": due_iso[:10] if due_iso else "Hoy",
            "daysOverdue": p.get("_dias_retraso", 0),
            "status": "OVERDUE",
        })

    resumen = {
        "metricas": {
            "totalLoans": total_prestamos_count,
            "totalLoansGrowth": f"{total_prestamos_count} registros totales",
            "activeLoans": activos_count,
            "returnedLoans": devueltos_count,
            "returnedGrowth": f"{devueltos_count} devueltos",
            "overdueLoans": vencidos_count,
            "overdueDifference": "Al día" if vencidos_count == 0 else f"{vencidos_count} con retraso",
        },
        "tendencia_mensual": tendencia_mensual,
        "libros_top": libros_top,
        "distribucion_estados": distribucion_estados,
        "categorias_solicitadas": categorias_metrics,
        "actividad_reciente": overdue_loans,
        "alertas": {
            "ejemplares_no_disponibles": len(lista_ejemplares_no_disp),
            "multas_pendientes": multas_pendientes_monto,
            "prestamos_vencidos": vencidos_count,
            "detalle_ejemplares_no_disponibles": lista_ejemplares_no_disp,
            "detalle_multas_pendientes": lista_multas_pendientes,
            "detalle_prestamos_vencidos": overdue_loans,
        },
    }
    _siabuc_section_cache[sec_key] = {"data": resumen, "expires_at": time.time() + 60.0}
    return resumen


@router.get("/siabuc/tab/{tab_name}")
async def get_siabuc_tab(
    tab_name: str,
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Retorna bajo demanda un bloque SIABUC específico: circulacion, procesos, inventario o servicios."""
    valid_tabs = {"circulacion", "procesos", "inventario", "servicios"}
    if tab_name not in valid_tabs:
        raise HTTPException(status_code=404, detail=f"Pestaña SIABUC inválida: {tab_name}")

    s_date, e_date = _normalize_date_bounds(start_date, end_date)
    full_cache_key = f"{s_date or ''}_{e_date or ''}"
    now_ts = time.time()

    full_cached = _siabuc_cache.get(full_cache_key)
    if full_cached is not None and now_ts < full_cached.get("expires_at", 0):
        full_key_map = {
            "circulacion": "circulacion",
            "procesos": "procesos_tecnicos",
            "inventario": "inventario",
            "servicios": "servicios",
        }
        return full_cached["data"][full_key_map[tab_name]]

    sec_key = f"tab:{tab_name}:{full_cache_key}"
    sec_cached = _siabuc_section_cache.get(sec_key)
    if sec_cached is not None and now_ts < sec_cached.get("expires_at", 0):
        return sec_cached["data"]

    headers = _supabase_headers()
    base = settings.SUPABASE_URL.rstrip("/")

    async with httpx.AsyncClient(timeout=30.0) as client:
        if tab_name == "circulacion":
            await _sync_overdue_loans_if_needed(client, headers)
            prestamos_url = _append_date_filters(
                f"{base}/rest/v1/prestamos?select=id,ejemplar_id,tipo_prestamo,renovaciones_count,"
                "tipos_prestamo(clave),usuarios:usuarios!prestamos_usuario_id_fkey(dependencia_o_area,tipos_usuario(nombre),carreras(nombre)),"
                "instituciones_convenio(nombre),ejemplares(libros(titulo))&order=fecha_prestamo.desc",
                "fecha_prestamo",
                s_date,
                e_date,
            )
            sanciones_url = _append_date_filters(
                f"{base}/rest/v1/sanciones_multas?select=*,usuarios(id,nombre_completo,email,matricula_o_nomina,telefono,carreras(nombre)),"
                "prestamos(id,fecha_prestamo,fecha_limite_devolucion,ejemplares(codigo_inventario,libros(titulo)))&order=created_at.desc",
                "created_at",
                s_date,
                e_date,
            )
            prestamos, sanciones = await asyncio.gather(
                _fetch_all_paginated(client, prestamos_url, headers),
                _fetch_all_paginated(client, sanciones_url, headers),
            )

            prestamos_por_tipo: Dict[str, int] = {}
            prestamos_por_carrera: Dict[str, int] = {}
            frecuencia_libros: Dict[str, int] = {}
            renovaciones_totales = 0
            prestamos_sala = 0
            prestamos_domicilio = 0

            for p in prestamos:
                t_nombre = (p.get("usuarios") or {}).get("tipos_usuario", {}).get("nombre") if isinstance(p.get("usuarios"), dict) else None
                if not t_nombre:
                    t_nombre = "Préstamo Interbibliotecario (Convenio)" if p.get("instituciones_convenio") else "Estudiante / Lector Regular"
                prestamos_por_tipo[t_nombre] = prestamos_por_tipo.get(t_nombre, 0) + 1

                carrera_obj = (p.get("usuarios") or {}).get("carreras") if isinstance(p.get("usuarios"), dict) else None
                carrera = carrera_obj.get("nombre") if isinstance(carrera_obj, dict) else None
                if not carrera and isinstance(p.get("usuarios"), dict):
                    carrera = p.get("usuarios").get("dependencia_o_area")
                if not carrera and p.get("instituciones_convenio"):
                    carrera = (p.get("instituciones_convenio") or {}).get("nombre") or "Institución Externa en Convenio"
                carrera = carrera or "General / Sin especificar"
                prestamos_por_carrera[carrera] = prestamos_por_carrera.get(carrera, 0) + 1

                tipo_info = p.get("tipos_prestamo") if isinstance(p.get("tipos_prestamo"), dict) else {}
                tipo_clave = tipo_info.get("clave") or p.get("tipo_prestamo") or "domicilio"
                if tipo_clave == "sala":
                    prestamos_sala += 1
                else:
                    prestamos_domicilio += 1
                renovaciones_totales += (p.get("renovaciones_count") or 0)

                ej = p.get("ejemplares") or {}
                lb = ej.get("libros") or {} if isinstance(ej, dict) else {}
                titulo = lb.get("titulo") if isinstance(lb, dict) else None
                if not titulo:
                    titulo = f"Material Ejemplar #{p.get('ejemplar_id', 'N/A')}"
                frecuencia_libros[titulo] = frecuencia_libros.get(titulo, 0) + 1

            ranking_acervo = sorted(
                [{"titulo": k, "solicitudes": v} for k, v in frecuencia_libros.items()],
                key=lambda x: x["solicitudes"],
                reverse=True,
            )[:10]

            total_multas_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones)
            multas_pendientes_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones if s.get("estado_pago") == "pendiente")
            multas_recaudadas_monto = sum(float(s.get("monto_multa") or 0) for s in sanciones if s.get("estado_pago") == "pagado")
            usuarios_sancionados_count = len(set(s.get("usuario_id") for s in sanciones if s.get("usuario_id")))
            sanciones_por_tipo: Dict[str, int] = {}
            for s in sanciones:
                st = s.get("tipo_sancion") or "multa"
                sanciones_por_tipo[st] = sanciones_por_tipo.get(st, 0) + 1

            data = {
                "total_prestamos": len(prestamos),
                "prestamos_sala": prestamos_sala,
                "prestamos_domicilio": prestamos_domicilio,
                "renovaciones": renovaciones_totales,
                "prestamos_por_tipo_usuario": [{"tipo": k, "cantidad": v} for k, v in prestamos_por_tipo.items()],
                "prestamos_por_carrera": [{"carrera": k, "cantidad": v} for k, v in prestamos_por_carrera.items()],
                "frecuencia_acervo": ranking_acervo,
                "sanciones": {
                    "usuarios_sancionados": usuarios_sancionados_count,
                    "total_sanciones": len(sanciones),
                    "monto_total": total_multas_monto,
                    "monto_pendiente": multas_pendientes_monto,
                    "monto_recaudado": multas_recaudadas_monto,
                    "por_tipo": [{"tipo": k, "cantidad": v} for k, v in sanciones_por_tipo.items()],
                    "detalle": sanciones,
                },
            }
        elif tab_name == "procesos":
            libros, ejemplares = await asyncio.gather(
                _fetch_all_paginated(
                    client,
                    f"{base}/rest/v1/libros?select=id,created_at,usuarios:usuarios!libros_creado_por_id_fkey(nombre_completo)&order=created_at.desc,id.asc",
                    headers,
                ),
                _fetch_all_paginated(client, f"{base}/rest/v1/ejemplares?select=id&order=id.asc", headers),
            )
            catalogadores: Dict[str, int] = {}
            altas_por_anio: Dict[str, int] = {}
            for l in libros:
                u_info = l.get("usuarios")
                cat_nombre = u_info.get("nombre_completo") if isinstance(u_info, dict) else None
                cat_nombre = cat_nombre or "Administrador General"
                catalogadores[cat_nombre] = catalogadores.get(cat_nombre, 0) + 1
                created = l.get("created_at")
                anio = "2026"
                if created:
                    try:
                        anio = str(datetime.fromisoformat(created.replace("Z", "+00:00")).year)
                    except Exception:
                        anio = "2026"
                altas_por_anio[anio] = altas_por_anio.get(anio, 0) + 1
            data = {
                "total_titulos": len(libros),
                "total_ejemplares": len(ejemplares),
                "productividad_catalogador": [{"catalogador": k, "fichas_creadas": v} for k, v in catalogadores.items()],
                "altas_por_periodo": [{"periodo": k, "titulos": v} for k, v in altas_por_anio.items()],
            }
        elif tab_name == "inventario":
            ejemplares, libros = await asyncio.gather(
                _fetch_all_paginated(client, f"{base}/rest/v1/ejemplares?select=id,estado&order=id.asc", headers),
                _fetch_all_paginated(client, f"{base}/rest/v1/libros?select=id,clasificacion_dewey,libro_temas(temas(codigo))&order=id.asc", headers),
            )
            ejemplares_estados: Dict[str, int] = {}
            for ej in ejemplares:
                est = ej.get("estado") or "disponible"
                ejemplares_estados[est] = ejemplares_estados.get(est, 0) + 1
            dewey_counts = {v: 0 for v in DEWEY_LABELS.values()}
            for l in libros:
                dewey_grp = get_dewey_group(l.get("clasificacion_dewey"), l.get("libro_temas"))
                dewey_counts[dewey_grp] = dewey_counts.get(dewey_grp, 0) + 1
            dewey_stats = [{"clasificacion": k, "cantidad": v} for k, v in dewey_counts.items() if v > 0]
            if not dewey_stats:
                dewey_stats = [{"clasificacion": "000 Obras Generales y Computación", "cantidad": len(libros)}]
            data = {
                "existencias_totales": len(ejemplares),
                "distribucion_estados": [{"estado": k.capitalize(), "cantidad": v} for k, v in ejemplares_estados.items()],
                "existencias_dewey": dewey_stats,
                "perdidos_o_bajas": ejemplares_estados.get("extraviado", 0) + ejemplares_estados.get("baja", 0),
            }
        else:  # servicios
            reservas_url = _append_date_filters(
                f"{base}/rest/v1/reservas_espacios?select=*,espacios_biblioteca(nombre,tipo),usuarios(nombre_completo)&order=created_at.desc",
                "created_at",
                s_date,
                e_date,
            )
            sesiones_url = _append_date_filters(
                f"{base}/rest/v1/sesiones_computo?select=*,equipos_computo(codigo),usuarios(nombre_completo)&order=created_at.desc",
                "created_at",
                s_date,
                e_date,
            )
            espacios_resp, reservas, equipos_resp, sesiones_computo = await asyncio.gather(
                client.get(f"{base}/rest/v1/espacios_biblioteca?select=id&order=id.asc", headers=headers),
                _fetch_all_paginated(client, reservas_url, headers),
                client.get(f"{base}/rest/v1/equipos_computo?select=id&order=id.asc", headers=headers),
                _fetch_all_paginated(client, sesiones_url, headers),
            )
            espacios = espacios_resp.json() if espacios_resp.status_code == 200 else []
            equipos = equipos_resp.json() if equipos_resp.status_code == 200 else []
            espacios_uso: Dict[str, int] = {}
            for r in reservas:
                esp_nombre = (r.get("espacios_biblioteca") or {}).get("nombre") if isinstance(r.get("espacios_biblioteca"), dict) else "Cubículo / Sala"
                esp_nombre = esp_nombre or "Sala de Estudio"
                espacios_uso[esp_nombre] = espacios_uso.get(esp_nombre, 0) + 1
            minutos_computo = sum(int(sc.get("duracion_minutos") or 0) for sc in sesiones_computo)
            data = {
                "espacios": {
                    "total_espacios": len(espacios),
                    "total_reservas": len(reservas),
                    "uso_por_espacio": [{"espacio": k, "reservas": v} for k, v in espacios_uso.items()],
                    "detalle_reservas": reservas,
                },
                "computo": {
                    "total_equipos": len(equipos),
                    "total_sesiones": len(sesiones_computo),
                    "minutos_totales": minutos_computo,
                    "horas_totales": round(minutos_computo / 60, 1),
                    "detalle_sesiones": sesiones_computo,
                },
            }

    _siabuc_section_cache[sec_key] = {"data": data, "expires_at": time.time() + 60.0}
    return data


@router.get("/siabuc/catalogos")
async def get_siabuc_catalogos(
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Retorna los catálogos ligeros para el modal de Capturar Registro bajo demanda."""
    sec_key = "catalogos"
    now_ts = time.time()
    sec_cached = _siabuc_section_cache.get(sec_key)
    if sec_cached is not None and now_ts < sec_cached.get("expires_at", 0):
        return sec_cached["data"]

    headers = _supabase_headers()
    base = settings.SUPABASE_URL.rstrip("/")

    async with httpx.AsyncClient(timeout=30.0) as client:
        usuarios, espacios_resp, equipos_resp, ejemplares = await asyncio.gather(
            _fetch_all_paginated(client, f"{base}/rest/v1/usuarios?select=id,nombre_completo,email&order=nombre_completo.asc", headers),
            client.get(f"{base}/rest/v1/espacios_biblioteca?select=id,nombre,tipo&order=id.asc", headers=headers),
            client.get(f"{base}/rest/v1/equipos_computo?select=id,codigo,ubicacion_sala&order=id.asc", headers=headers),
            _fetch_all_paginated(client, f"{base}/rest/v1/ejemplares?select=id,codigo_inventario,estado&order=codigo_inventario.asc,id.asc", headers),
        )
        espacios = espacios_resp.json() if espacios_resp.status_code == 200 else []
        equipos = equipos_resp.json() if equipos_resp.status_code == 200 else []

    data = {
        "usuarios": [{"id": u.get("id"), "nombre": u.get("nombre_completo"), "email": u.get("email")} for u in usuarios],
        "espacios": [{"id": e.get("id"), "nombre": e.get("nombre"), "tipo": e.get("tipo")} for e in espacios],
        "equipos": [{"id": eq.get("id"), "codigo": eq.get("codigo"), "ubicacion": eq.get("ubicacion_sala")} for eq in equipos],
        "ejemplares": [{"id": ej.get("id"), "codigo": ej.get("codigo_inventario"), "estado": ej.get("estado")} for ej in ejemplares],
    }
    _siabuc_section_cache[sec_key] = {"data": data, "expires_at": time.time() + 120.0}
    return data


# Endpoints para capturar / ingresar valores en la base de datos
@router.post("/sancion")
async def create_sancion(payload: CreateSancionPayload, admin: Dict[str, Any] = Depends(require_admin)):
    """Registra una nueva sanción o multa contable en Supabase."""
    invalidate_siabuc_cache()
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    body = {
        "usuario_id": payload.usuario_id,
        "tipo_sancion": payload.tipo_sancion,
        "monto_multa": payload.monto_multa,
        "estado_pago": payload.estado_pago,
        "motivo": payload.motivo
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(f"{settings.SUPABASE_URL}/rest/v1/sanciones_multas", json=body, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return resp.json()


@router.post("/reserva-espacio")
async def create_reserva_espacio(payload: CreateReservaEspacioPayload, admin: Dict[str, Any] = Depends(require_admin)):
    """Registra una reserva u ocupación de cubículo / sala en Supabase."""
    invalidate_siabuc_cache()
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    body = {
        "usuario_id": payload.usuario_id,
        "espacio_id": payload.espacio_id,
        "inicio": payload.inicio,
        "fin": payload.fin,
        "estado": payload.estado
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(f"{settings.SUPABASE_URL}/rest/v1/reservas_espacios", json=body, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return resp.json()


@router.post("/sesion-computo")
async def create_sesion_computo(payload: CreateSesionComputoPayload, admin: Dict[str, Any] = Depends(require_admin)):
    """Registra una sesión de uso de equipo de cómputo en Supabase."""
    invalidate_siabuc_cache()
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    now_iso = datetime.now().isoformat()
    body = {
        "usuario_id": payload.usuario_id,
        "equipo_id": payload.equipo_id,
        "inicio": now_iso,
        "duracion_minutos": payload.duracion_minutos
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(f"{settings.SUPABASE_URL}/rest/v1/sesiones_computo", json=body, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return resp.json()


@router.post("/ejemplar-estado")
async def update_ejemplar_estado(payload: UpdateEjemplarEstadoPayload, admin: Dict[str, Any] = Depends(require_admin)):
    """Actualiza el estado de un ejemplar (por ejemplo: baja, extraviado, en mantenimiento)."""
    invalidate_siabuc_cache()
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    body: Dict[str, Any] = {"estado": payload.estado}
    if payload.observaciones:
        body["observaciones"] = payload.observaciones
    if payload.estado in ["baja", "extraviado"]:
        body["fecha_baja"] = datetime.now().isoformat()

    async with httpx.AsyncClient() as client:
        resp = await client.patch(
            f"{settings.SUPABASE_URL}/rest/v1/ejemplares?id=eq.{payload.ejemplar_id}",
            json=body,
            headers=headers
        )
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        return resp.json()


# ==============================================================================
# MODELO COMÚN DE REPORTE Y EXPORTACIÓN REAL (EXCEL .XLSX Y PDF .PDF)
# ==============================================================================

@router.get("/catalog")
async def get_reports_catalog(admin: Dict[str, Any] = Depends(require_admin)) -> List[Dict[str, str]]:
    """Retorna el catálogo oficial de reportes disponibles."""
    return REPORT_CATALOG


@router.get("/model")
async def get_report_model_endpoint(
    report_id: str = Query(..., description="Identificador del reporte"),
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    search: str = Query("", description="Texto de búsqueda aplicado al detalle"),
    page: int = Query(1, ge=1, description="Página de la tabla de detalle"),
    page_size: int = Query(25, ge=1, le=200, description="Filas por página en vista previa"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """
    Retorna el modelo común del reporte paginado para vista previa (KPIs, gráficas y página solicitada).
    """
    try:
        model = await build_report_model(
            report_id=report_id,
            start_date=start_date,
            end_date=end_date,
            search_query=search,
        )
        return paginate_report_model(model, page=page, page_size=page_size)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Error al construir el modelo de reporte: {str(exc)}",
        )


@router.get("/export/excel")
async def export_report_excel_endpoint(
    report_id: str = Query(..., description="Identificador del reporte"),
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    search: str = Query("", description="Texto de búsqueda aplicado al detalle"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Response:
    """
    Genera y descarga un libro Excel (.xlsx) real con 3 hojas (Resumen, Detalle, Criterios)
    y gráficas nativas de Excel a partir de los datos reales de Supabase.
    """
    try:
        model = await build_report_model(
            report_id=report_id,
            start_date=start_date,
            end_date=end_date,
            search_query=search,
        )
        xlsx_bytes = await asyncio.to_thread(export_report_to_xlsx, model)
        filename = f"{model['default_file_name']}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Error al generar el archivo Excel: {str(exc)}",
        )


@router.get("/export/pdf")
async def export_report_pdf_endpoint(
    report_id: str = Query(..., description="Identificador del reporte"),
    start_date: Optional[str] = Query(None, description="Fecha inicial YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Fecha final YYYY-MM-DD"),
    search: str = Query("", description="Texto de búsqueda aplicado al detalle"),
    admin: Dict[str, Any] = Depends(require_admin),
) -> Response:
    """
    Genera y descarga un documento PDF (.pdf) independiente con resumen ejecutivo,
    detalle multipágina con encabezados repetidos, numeración y notas metodológicas.
    """
    try:
        model = await build_report_model(
            report_id=report_id,
            start_date=start_date,
            end_date=end_date,
            search_query=search,
        )
        pdf_bytes = await asyncio.to_thread(export_report_to_pdf, model)
        filename = f"{model['default_file_name']}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Error al generar el archivo PDF: {str(exc)}",
        )
