-- =============================================================================
-- Rollback de: 20261130_reportes_y_consultas_indices.sql
-- Elimina únicamente los 9 índices creados por dicha migración.
-- =============================================================================

DROP INDEX IF EXISTS public.idx_libros_created_at_desc_id_asc;
DROP INDEX IF EXISTS public.idx_solicitudes_estado_fecha_desc;
DROP INDEX IF EXISTS public.idx_sanciones_estado_pago_created_desc;
DROP INDEX IF EXISTS public.idx_ejemplares_estado_codigo;
DROP INDEX IF EXISTS public.idx_ejemplares_libro_estado;
DROP INDEX IF EXISTS public.idx_prestamos_institucion_fecha_desc;
DROP INDEX IF EXISTS public.idx_prestamos_ejemplar_id;
DROP INDEX IF EXISTS public.idx_prestamos_no_devueltos_vencimiento;
DROP INDEX IF EXISTS public.idx_prestamos_fecha_prestamo_desc;
