# Contexto de Optimización y Handoff — Sistema de Acervo CIU

**Rama de trabajo:** `optimizacion-desistema`  
**Público objetivo del documento:** Desarrollador que continúa la optimización, validación en biblioteca y preparación a producción.  
**Estado:** Cambios implementados y validados en pruebas automatizadas locales (`pytest` backend `65/65`, `tsc -b && vite build`, `npm run lint`). **Sin despliegue en producción todavía.**

---

## 1. Resumen Ejecutivo

El sistema fue optimizado para operar con fluidez en equipos con recursos limitados (PC de la biblioteca con **Windows 7, 4 GB de RAM e internet lento**) y navegadores de escritorio actuales, sin romper compatibilidad ni modificar datos reales en producción.

Principales frentes resueltos:
1. **Compilación compatible sin overhead legacy:** `build.target: ['chrome109', 'firefox115']` en `frontend/vite.config.ts` sin `@vitejs/plugin-legacy`.
2. **Reducción del JS inicial:** code splitting por rutas con `React.lazy()` y carga bajo demanda de `xlsx` (`import('xlsx')`).
3. **Eliminación de Google Fonts CDN:** fuentes `Inter` y `Poppins` servidas localmente desde `/fonts/*.woff2`.
4. **Optimización de portadas y caché Nginx:** imágenes responsive/WebP, `loading="lazy"`, `decoding="async"`, `aspect-ratio`, caché largo para assets con hash y compresión gzip en `deploy/nginx-acervo.conf`.
5. **Índices en Supabase:** migración SQL versionada y script de rollback listos (pendiente aplicar y medir con `EXPLAIN ANALYZE` en Supabase).
6. **Caché de backend + Dashboard instantáneo:** caché en memoria por entidad, endpoint compacto `/api/v1/data/dashboard-snapshot`, consulta ligera `get_catalog_for_dashboard()`, paginación paralela en Supabase, pool HTTP keep-alive con cierre en shutdown, SWR con guarda de época, singleflight con `asyncio.shield` y precalentamiento al arranque (`lifespan`).
7. **Estabilidad en secciones operativas y reportes:**
   - `/admin/loans/new`: `useQuery` compartido, reintentos automáticos, recuperación al reconectar, botón de reintento y renderizado en ventana de 40 elementos.
   - `/admin/loans`: corrección del filtro `"Activo"` para incluir préstamos próximos a vencer y vencidos (`loan.status !== 'RETURNED'`).
   - Reportes PDF: escape XML/HTML en `_format_pdf_value()` para evitar fallos de ReportLab con `&`, `<`, `>`.

---

## 2. Historial de Commits Relevantes (`optimizacion-desistema`)

| Hash | Mensaje | Resumen de cambios |
|---|---|---|
| `1428ed6` | `build(frontend): configurar build.target para chrome 109 y firefox 115` | Agrega `build.target: ['chrome109', 'firefox115']` en `frontend/vite.config.ts`. |
| `373df93` | `perf(frontend): aplicar code splitting por rutas y carga bajo demanda de xlsx` | Convierte páginas a `React.lazy()` en `frontend/src/app/router.tsx` y mueve `xlsx` a `await import('xlsx')`. |
| `a984e82` | `perf: servir fuentes localmente sin Google Fonts CDN` | Descarga `.woff2` locales, configura `@font-face` (`font-display: swap`), preload crítico y elimina Google Fonts. |
| `bdcfa21` | `perf: optimizar portadas y cache de imagenes` | Optimiza portadas a WebP/responsive, añade lazy loading/dimensiones y configura caché/gzip en `deploy/nginx-acervo.conf`. |
| `a934bae` | `perf: agregar indices en supabase y ajustar gzip_types en nginx` | Quita `font/woff2` de `gzip_types` en Nginx y crea migración de índices + rollback SQL. |
| `94db0e0` | `perf: cache en backend y snapshot de dashboard para acelerar todas las secciones` | Extiende caché de `data_router.py` a usuarios, préstamos, solicitudes y catálogos; añade `/dashboard-snapshot` y `fetchWithTimeout.ts`. |
| `b5d9da2` | `perf: acelerar primera carga del dashboard con consulta ligera, paralelismo HTTP, SWR y precalentamiento` | Agrega `get_catalog_for_dashboard()`, `_fetch_paginated_parallel()`, `AsyncClient` keep-alive, SWR, singleflight y warmup en `main.py`. |
| `cd315c8` | `perf: cerrar optimizacion de cache y concurrencia del dashboard` | Cierra `AsyncClient` en shutdown (`lifespan`), añade `_dashboard_cache_epoch` contra sobrescritura SWR, `asyncio.shield` y `TimeoutError` en `fetchWithTimeout.ts` + 5 pruebas en `test_dashboard_cache.py`. |
| `6bc7f1d` | `test: validar compatibilidad en windows 7 y navegadores modernos` | Crea `docs/COMPATIBILIDAD_NAVEGADORES.md` y enlaza desde `README.md`. |
| `0c48d21` | `perf(loans): cache compartido, reintentos automaticos y renderizado paginado en nuevo prestamo` | Migra `AdminNewLoanPage.tsx` a `useQuery`, añade `throwOnError` en servicios, `retry: 2`, `refetchOnReconnect` y ventana DOM de 40 ítems. |
| `a3855de` | `chore: dejar build listo para pc de biblioteca` | Actualiza `docs/COMPATIBILIDAD_NAVEGADORES.md` con checklist de solo lectura y contingencia para Chrome 109. |
| `79db9a1` | `fix(loans): incluir prestamos proximos a vencer y vencidos al filtrar por Activo` | Corrige `LoansPage.tsx` para que el filtro `"Activo"` coincida con la tarjeta KPI (`loan.status !== 'RETURNED'`). |
| `0d095ec` | `fix(reports): escapar caracteres HTML/XML en celdas PDF de ReportLab` | Agrega `html.escape(..., quote=False)` en `_format_pdf_value()` de `report_exporters.py`. |

---

## 3. Detalle Técnico de las Optimizaciones

### 3.1 Code Splitting y `xlsx` bajo demanda
- **Rutas:** `frontend/src/app/router.tsx` usa `React.lazy()` (y `lazyNamed`) con `<Suspense>` para Dashboard, Catálogo, Usuarios, Solicitudes, Préstamos, Devoluciones, Búsqueda Inteligente, Reportes, Capturar Registro, Perfil y páginas del lector.
- **`xlsx` bajo demanda:** `excelParser.ts` importa `const XLSX = await import('xlsx')` únicamente cuando el usuario abre la carga masiva o descarga una plantilla. En el build actual, `xlsx` queda aislado en su propio chunk (`dist/assets/xlsx-*.js`, ~424 kB / ~141 kB gzip) y **no** forma parte de `dist/assets/index-*.js`.

### 3.2 Fuentes Locales sin Google Fonts CDN
- Se eliminaron todas las referencias a `fonts.googleapis.com` y `fonts.gstatic.com`.
- Los archivos viven en `frontend/public/fonts/` y se copian a `dist/fonts/`:
  - `inter-latin-400.woff2`, `inter-latin-500.woff2`, `inter-latin-600.woff2`, `inter-latin-700.woff2`
  - `poppins-latin-400.woff2`, `poppins-latin-500.woff2`, `poppins-latin-600.woff2`, `poppins-latin-700.woff2`
- Definidas mediante `@font-face` con `font-display: swap` y `<link rel="preload">` únicamente para la fuente principal crítica.

### 3.3 Portadas, Imágenes Estáticas y Nginx
- Conversión a WebP con tamaños responsive según uso real en interfaz.
- `loading="lazy"` y `decoding="async"` aplicados en imágenes fuera del primer viewport, reservando dimensiones/`aspect-ratio` para evitar saltos de layout (CLS).
- En `deploy/nginx-acervo.conf`:
  - Caché largo para assets con hash (`/assets/`).
  - Caché moderada para imágenes y fuentes estables.
  - Compresión gzip habilitada exclusivamente para `text/plain`, `text/css`, `application/javascript`, `application/json` e `image/svg+xml` (se excluyó `font/woff2` porque WOFF2 ya viene comprimido).

### 3.4 Índices de Supabase (Pendiente de `EXPLAIN ANALYZE`)
- Migración creada: `supabase/migrations/20261130_reportes_y_consultas_indices.sql`
- Reversión creada: `supabase/migrations/20261130_reportes_y_consultas_indices_rollback.sql`
- **Importante:** los índices fueron diseñados según los filtros y ordenamientos reales del backend, **pero aún no se han ejecutado ni validado con `EXPLAIN ANALYZE` contra la base de datos de producción**. Debe verificarse su uso real antes o inmediatamente después de aplicarlos en Supabase.

### 3.5 Caché del Backend, `dashboard-snapshot`, Warmup, SWR y Singleflight
- **`backend/app/api/v1/data_router.py`:**
  - Caché en memoria (`_data_cache`) de `60s` para `libros`, `usuarios`, `prestamos`, `solicitudes_admin`, `30s` para `solicitudes_user:{user_id}` y `300s` para `carreras`, `tipos_prestamo`, `instituciones`, `tipos_material`.
  - Invalidación inmediata en las 14 mutaciones (`POST`/`PATCH`/`DELETE`), limpiando siempre `dashboard_snapshot` e incrementando `_dashboard_cache_epoch`.
  - Endpoint `GET /api/v1/data/dashboard-snapshot`: retorna ~10 KB precalculados en servidor.
  - **SWR:** sirve caché fresco (`60s`) y stale (`+300s`) mientras refresca en segundo plano; `_dashboard_cache_epoch` evita que un refresco en vuelo sobrescriba datos invalidados por una mutación reciente.
  - **Singleflight:** `_get_or_compute_dashboard_snapshot()` usa `_inflight_snapshot_task` con `asyncio.shield(task)` para deduplicar peticiones concurrentes en frío sin cancelar el cálculo compartido si un cliente cierra la pestaña.
- **`backend/app/services/supabase_service.py`:**
  - Pool `httpx.AsyncClient` persistente con keep-alive (`_get_client()`), cerrado ordenadamente en `close()`.
  - `_fetch_paginated_parallel()` lee `Content-Range` (`Prefer: count=exact`) y descarga los lotes de 1000 en paralelo con `asyncio.gather`.
  - `get_catalog_for_dashboard()` consulta solo `id, titulo, clasificacion_dewey, libro_temas(temas(nombre)), ejemplares(estado)` cuando `libros` no está en caché.
- **`backend/app/main.py`:**
  - `lifespan` dispara `warmup_dashboard_cache()` al arrancar FastAPI y cierra `supabase_service.close()` al apagar.

### 3.6 "Registrar nuevo préstamo" y Manejo de Errores de Red
- `frontend/src/utils/fetchWithTimeout.ts`: timeout por defecto de `15000 ms`, limpia listeners de `AbortSignal` y lanza `Error` con `name = 'TimeoutError'` cuando vence el temporizador (para distinguirlo de `AbortError` de cancelación de usuario/React Query).
- `catalog.service.ts`, `users-managed.service.ts` y `loans-admin.service.ts` aceptan `{ throwOnError?: boolean; signal?: AbortSignal }` para no devolver `[]` silenciosamente ante fallos cuando el caller usa React Query.
- `frontend/src/pages/admin/AdminNewLoanPage.tsx`: usa `useQuery` compartido (`['admin-catalog']`, `['admin-users']`, `['loan-types']`, `['instituciones']`), `retry: 2` con backoff, `refetchOnReconnect: true`, botones de **Reintentar carga** por sección y ventana DOM inicial de `40` resultados (`PAGE_WINDOW = 40`).

### 3.7 Compatibilidad Chrome 109 y Firefox 115 ESR
- `frontend/vite.config.ts`: `build.target: ['chrome109', 'firefox115']`, **sin** `@vitejs/plugin-legacy`.
- Auditoría estática de `frontend/src/` y `frontend/dist/assets/*.js`: 0 usos de `AbortSignal.any`, `AbortSignal.timeout`, `structuredClone`, `crypto.randomUUID`, `Object.hasOwn`, `Array.prototype.at`, `.toSorted()`, `.toReversed()`, `.toSpliced()`, `Object.groupBy`, `Promise.withResolvers`, `top-level await`, `color-mix()` o `:has()`.
- `dist/` verificado con 0 referencias a `localhost`, `127.0.0.1` o Google Fonts.

---

## 4. Arquitectura del Servidor y Variables Recomendadas

```text
Navegador (Chrome 109 / FF 115 ESR / Modernos)
   │
   ▼  HTTP/HTTPS (:80 / :443)
Nginx (sirve frontend/dist estático + caché /assets/ y /fonts/)
   │
   ├── /          ──► try_files $uri /index.html (SPA React)
   └── /api/      ──► proxy_pass http://127.0.0.1:8000 (FastAPI + Uvicorn)
                         │
                         ▼
                      Supabase (PostgreSQL / PostgREST)
```

- **Recomendación para build de producción del frontend:** configurar `VITE_AI_API_URL=/api` (o rutas relativas `/api/...`) para que todas las llamadas pasen por el proxy `/api/` de Nginx hacia FastAPI en `127.0.0.1:8000` sin depender de `localhost` ni CORS de puertos internos.

> [!CAUTION]
> **Seguridad — Credenciales en `docs/ReadmeServer.md`:**  
> El archivo `docs/ReadmeServer.md` contiene credenciales de acceso al servidor en **texto plano**. **No** deben copiarse en commits, issues ni documentación nueva. Se recomienda **rotar esas contraseñas/llaves y limpiar el archivo** (o mover los secretos a un gestor seguro) antes de entregar el proyecto final.

---

## 5. Pendientes Antes de Producción

1. **Aplicar y medir índices en Supabase:** ejecutar `supabase/migrations/20261130_reportes_y_consultas_indices.sql` y validar con `EXPLAIN ANALYZE` que los índices se utilizan en las consultas reales de catálogo, préstamos, solicitudes, devoluciones, usuarios y reportes.
2. **Despliegue en servidor de pruebas/biblioteca:** actualizar código, compilar frontend (`npm run build` con `VITE_AI_API_URL=/api`), reiniciar servicio FastAPI/Uvicorn y recargar configuración de Nginx (`deploy/nginx-acervo.conf`).
3. **Validación de caché en servidor real:** verificar en logs de FastAPI que `[Warmup] Caché de Dashboard precalentado exitosamente` corre al arranque, que `dashboard-snapshot` responde rápido y que las mutaciones invalidan el caché inmediatamente.
4. **Prueba física en la PC de la biblioteca:** validar en Windows 7 (4 GB RAM) con `Chrome 109.0.5414.120` y `Firefox 115 ESR` en resolución `1366x768`.

---

## 6. Checklist de Solo Lectura para la Visita a la Biblioteca

> **Regla estricta:** no crear usuarios, libros, ejemplares, préstamos ni solicitudes de prueba, ni importar archivos Excel sobre la base real.

- [ ] **Login:** iniciar sesión con una cuenta existente en Chrome `109.0.5414.120` y Firefox `115 ESR`.
- [ ] **Consola (`F12` → Console):** confirmar 0 errores de sintaxis, módulos ESM, promesas no capturadas ni `404`.
- [ ] **Fuentes locales (`F12` → Network → Font):** confirmar carga desde `/fonts/*.woff2` (`200`) y 0 peticiones a Google Fonts.
- [ ] **Chunks (`F12` → Network → JS):** confirmar carga por ruta y que `xlsx-*.js` solo se descarga al abrir carga masiva o plantilla.
- [ ] **Dashboard:** verificar carga de KPIs, gráficas, actividad reciente y alertas; anotar tiempo de primera carga.
- [ ] **Catálogo:** buscar un libro y abrir su detalle sin modificarlo.
- [ ] **Préstamos y Devoluciones:** revisar listas, filtro `"Activo"` y abrir `/admin/loans/new` solo para comprobar carga de usuarios, modalidades y libros (sin guardar préstamo).
- [ ] **Solicitudes y Usuarios:** revisar bandejas y filtros en solo lectura.
- [ ] **Plantilla Excel:** abrir modal de carga masiva y **solo descargar la plantilla** (sin importar archivo).
- [ ] **Resolución:** verificar visualización correcta en `1366x768` y en resolución mayor.

---

## 7. Contingencia si Chrome 109 Falla en la Biblioteca

1. Abrir `F12` → **Console** y copiar el mensaje exacto de error junto con el archivo/línea del chunk donde ocurrió.
2. Probar la misma acción en **Firefox `115 ESR`** para confirmar si el problema es exclusivo de Chrome 109 o general.
3. **Criterio de corrección:**
   - Si falta una **API web puntual** (ej. método moderno de JS/DOM), agregar únicamente un polyfill mínimo para esa API.
   - **Solo** si falla por soporte de ES Modules (`<script type="module">` o `import.meta`), evaluar `@vitejs/plugin-legacy` en un lote específico.

---

## 8. Comandos Útiles

### Frontend
```bash
cd frontend
npx tsc -b && npx vite build
npm run lint
```

### Backend (pruebas y salud)
```bash
cd backend
..\.venv\Scripts\python.exe -m pytest -q
# En servidor Linux/producción:
curl -s http://127.0.0.1:8000/health
```

### Nginx (en el servidor)
```bash
sudo nginx -t
sudo systemctl reload nginx
```
