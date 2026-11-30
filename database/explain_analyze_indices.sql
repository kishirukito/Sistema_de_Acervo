-- =============================================================================
-- Script de medición EXPLAIN (ANALYZE, BUFFERS) para ejecutar en Supabase SQL Editor
-- ANTES y DESPUÉS de aplicar supabase/migrations/20261130_reportes_y_consultas_indices.sql
-- =============================================================================

-- Q1: Préstamos del periodo ordenados por fecha_prestamo DESC (SIABUC resumen, rep-carreras, rep-cedula)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, usuario_id, ejemplar_id, fecha_prestamo, estado
FROM public.prestamos
WHERE fecha_prestamo >= NOW() - INTERVAL '90 days'
ORDER BY fecha_prestamo DESC
LIMIT 1000;

-- Q2: Detección de préstamos activos vencidos y morosidad (rep-morosidad, sync vencidos)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, usuario_id, ejemplar_id, fecha_limite_devolucion, estado
FROM public.prestamos
WHERE fecha_devolucion_real IS NULL
  AND estado = 'activo'
  AND fecha_limite_devolucion <= NOW()
ORDER BY fecha_limite_devolucion ASC;

-- Q3: Conteo histórico de préstamos por ejemplar (rep-inventario)
EXPLAIN (ANALYZE, BUFFERS)
SELECT ejemplar_id, COUNT(*)
FROM public.prestamos
GROUP BY ejemplar_id;

-- Q4: Préstamos interbibliotecarios por institución y fecha (rep-convenios)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, institucion_id, fecha_prestamo, folio_oficio
FROM public.prestamos
WHERE institucion_id IS NOT NULL
ORDER BY fecha_prestamo DESC
LIMIT 1000;

-- Q5: Disponibilidad de ejemplares por libro (catálogo y vector_service)
EXPLAIN (ANALYZE, BUFFERS)
SELECT libro_id, estado
FROM public.ejemplares
WHERE libro_id IN (SELECT id FROM public.libros LIMIT 20);

-- Q6: Ejemplares no disponibles para alertas (SIABUC resumen)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, codigo_inventario, estado
FROM public.ejemplares
WHERE estado IN ('prestado', 'mantenimiento', 'extraviado', 'baja')
ORDER BY codigo_inventario ASC
LIMIT 1000;

-- Q7: Sanciones pendientes de cobro (SIABUC resumen, rep-sanciones)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, usuario_id, monto_multa, created_at
FROM public.sanciones_multas
WHERE estado_pago = 'pendiente'
ORDER BY created_at DESC
LIMIT 1000;

-- Q8: Solicitudes activas en cola de espera (rep-acervo, solicitudes admin)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, libro_id, fecha_solicitud, estado
FROM public.solicitudes_prestamo
WHERE estado IN ('pendiente', 'aprobada')
ORDER BY fecha_solicitud DESC
LIMIT 1000;

-- Q9: Paginación de libros por fecha de alta (SIABUC procesos/resumen)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, titulo, clasificacion_dewey, created_at
FROM public.libros
ORDER BY created_at DESC, id ASC
LIMIT 1000;
