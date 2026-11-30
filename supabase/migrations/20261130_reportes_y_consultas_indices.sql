-- =============================================================================
-- Migración: 20261130_reportes_y_consultas_indices.sql
-- Descripción: Índices compuestos y parciales justificados para acelerar las
--              consultas más frecuentes de Reportes, Catálogo, Préstamos,
--              Devoluciones, Sanciones y Solicitudes en Supabase/PostgreSQL.
-- Regla: No duplica índices ya existentes (ej. usuarios.email UNIQUE,
--        libros.isbn, libros.titulo, ejemplares.codigo_inventario,
--        prestamos.usuario_id, prestamos.estado, solicitudes_prestamo.usuario_id/libro_id).
-- =============================================================================

-- 1. Préstamos por rango de fechas y orden descendente (SIABUC resumen/circulación, rep-carreras, rep-acervo, rep-cedula)
CREATE INDEX IF NOT EXISTS idx_prestamos_fecha_prestamo_desc
    ON public.prestamos (fecha_prestamo DESC);

-- 2. Préstamos no devueltos por estado y fecha límite (sincronización automática de vencidos y rep-morosidad)
CREATE INDEX IF NOT EXISTS idx_prestamos_no_devueltos_vencimiento
    ON public.prestamos (estado, fecha_limite_devolucion ASC)
    WHERE fecha_devolucion_real IS NULL;

-- 3. Conteo histórico de préstamos por ejemplar y joins desde ejemplares (rep-inventario, disponibilidad)
CREATE INDEX IF NOT EXISTS idx_prestamos_ejemplar_id
    ON public.prestamos (ejemplar_id);

-- 4. Préstamos interbibliotecarios por institución y fecha (rep-convenios)
CREATE INDEX IF NOT EXISTS idx_prestamos_institucion_fecha_desc
    ON public.prestamos (institucion_id, fecha_prestamo DESC)
    WHERE institucion_id IS NOT NULL;

-- 5. Ejemplares por libro y estado (joins catálogo/vector_service para disponibilidad por libro)
CREATE INDEX IF NOT EXISTS idx_ejemplares_libro_estado
    ON public.ejemplares (libro_id, estado);

-- 6. Ejemplares por estado y código de inventario (alertas de no disponibles y rep-inventario)
CREATE INDEX IF NOT EXISTS idx_ejemplares_estado_codigo
    ON public.ejemplares (estado, codigo_inventario ASC);

-- 7. Sanciones por estado de pago y fecha (SIABUC resumen/circulación y rep-sanciones)
CREATE INDEX IF NOT EXISTS idx_sanciones_estado_pago_created_desc
    ON public.sanciones_multas (estado_pago, created_at DESC);

-- 8. Solicitudes por estado y fecha de solicitud (bandeja admin y rep-acervo)
CREATE INDEX IF NOT EXISTS idx_solicitudes_estado_fecha_desc
    ON public.solicitudes_prestamo (estado, fecha_solicitud DESC);

-- 9. Libros ordenados por fecha de alta e ID (paginación determinista en SIABUC procesos/resumen)
CREATE INDEX IF NOT EXISTS idx_libros_created_at_desc_id_asc
    ON public.libros (created_at DESC, id ASC);

-- =============================================================================
-- REVERSIÓN (ver también 20261130_reportes_y_consultas_indices_rollback.sql):
--   DROP INDEX IF EXISTS public.idx_libros_created_at_desc_id_asc;
--   DROP INDEX IF EXISTS public.idx_solicitudes_estado_fecha_desc;
--   DROP INDEX IF EXISTS public.idx_sanciones_estado_pago_created_desc;
--   DROP INDEX IF EXISTS public.idx_ejemplares_estado_codigo;
--   DROP INDEX IF EXISTS public.idx_ejemplares_libro_estado;
--   DROP INDEX IF EXISTS public.idx_prestamos_institucion_fecha_desc;
--   DROP INDEX IF EXISTS public.idx_prestamos_ejemplar_id;
--   DROP INDEX IF EXISTS public.idx_prestamos_no_devueltos_vencimiento;
--   DROP INDEX IF EXISTS public.idx_prestamos_fecha_prestamo_desc;
-- =============================================================================
