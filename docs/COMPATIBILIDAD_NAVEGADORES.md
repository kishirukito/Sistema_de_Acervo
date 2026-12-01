# Compatibilidad de Navegadores y Guía para PC de Biblioteca

## 1. Navegadores Soportados

| Entorno | Navegador | Versión mínima / recomendada | Notas |
|---|---|---|---|
| **PC de Biblioteca (Windows 7, 4 GB RAM)** | Google Chrome | `109.0.5414.120` (última compatible con Win 7) | Objetivo principal de compilación (`chrome109`) |
| **PC de Biblioteca (Windows 7, 4 GB RAM)** | Mozilla Firefox | `115 ESR` (última rama compatible con Win 7) | Objetivo principal de compilación (`firefox115`) |
| **Equipos recientes (Windows 10/11, macOS, Linux)** | Chrome / Edge / Firefox | Versiones actuales estables | Compatibilidad completa sin regresión |

---

## 2. Configuración de Compilación y Decisión Técnica

En `frontend/vite.config.ts` se mantiene el build moderno con:

```ts
build: {
  target: ['chrome109', 'firefox115'],
}
```

### Por qué **no** se usa `@vitejs/plugin-legacy` actualmente
- Chrome 109 y Firefox 115 ESR soportan de forma nativa ES Modules (`<script type="module">`), `import()`, `import.meta.url`, `async/await`, `fetch`, `AbortController`, optional chaining (`?.`) y nullish coalescing (`??`).
- El análisis estático de `frontend/src/` y del bundle compilado (`frontend/dist/assets/*.js`) confirmó **0 ocurrencias** de APIs posteriores a esas versiones (`AbortSignal.any`, `Object.hasOwn` no requerido fuera de soporte, `Object.groupBy`, `Promise.withResolvers`, `.toSorted()`, `.toReversed()`, `.toSpliced()`, `color-mix()`, `:has()`, o `top-level await`).
- Evitar `plugin-legacy` mantiene el bundle ligero para conexiones lentas y equipos con 4 GB de RAM.
- **Criterio de cambio:** solo se evaluará `@vitejs/plugin-legacy` si la prueba presencial en Windows 7 demuestra un fallo de sintaxis ESM o de carga de módulos que no pueda resolverse con un polyfill puntual.

---

## 3. Configuración Recomendada para la PC de la Biblioteca (Windows 7)

1. **Navegador:** usar **Chrome 109.0.5414.120** o **Firefox 115 ESR** (evitar Internet Explorer o versiones antiguas de Chrome < 109 / Firefox < 115).
2. **Memoria (4 GB RAM):** cerrar pestañas pesadas innecesarias; la aplicación descarga únicamente el chunk de la ruta activa mediante `React.lazy()` y solo descarga la librería `xlsx` (~424 kB, ~141 kB gzip) cuando se abre carga masiva o descarga de plantilla.
3. **Tipografías sin internet rápido:** las fuentes se sirven localmente desde `/fonts/*.woff2` sin peticiones a Google Fonts CDN.
4. **Resolución mínima probada objetivo:** `1366x768` (pantallas estándar de biblioteca) y superiores (`1920x1080`).

---

## 4. Lista de Verificación Manual — PC de la Biblioteca (Windows 7)

Ejecutar en **Chrome 109.0.5414.120** y en **Firefox 115 ESR**:

- [ ] **Primera carga y fuentes locales:** abrir la app con DevTools (`F12` → Network) y verificar que las fuentes cargan desde `/fonts/*.woff2` con estado `200` y **0 peticiones** a `fonts.googleapis.com` o `fonts.gstatic.com`.
- [ ] **Consola limpia:** revisar tab Console en DevTools; confirmar **0 errores** de sintaxis, módulos ESM, promesas no capturadas ni recursos `404`.
- [ ] **Chunks bajo demanda:** verificar en Network que al navegar entre rutas se descargan únicamente los chunks `.js`/`.css` correspondientes.
- [ ] **Flujo completo de pantallas:**
  - [ ] Login e inicio de sesión
  - [ ] Dashboard (KPIs, gráficas, actividad reciente, alertas)
  - [ ] Catálogo (búsqueda, paginación, detalle)
  - [ ] Préstamos y Devoluciones
  - [ ] Solicitudes de alumnos
  - [ ] Usuarios
- [ ] **Carga masiva de Excel (`xlsx` bajo demanda):** abrir modal de carga masiva de libros/usuarios, verificar en Network que `xlsx-*.js` se descarga en ese momento, descargar plantilla Excel y validar un archivo de prueba.
- [ ] **Diseño responsive:** verificar en `1366x768` y en una resolución mayor (`1920x1080`) que no haya desbordamientos ni traslapes.
- [ ] **Medición de tiempos:**
  - Tiempo de primera carga (Login): `_____ s`
  - Tiempo de carga del Dashboard: `_____ s`
  - Observaciones visuales / consola: `_______________________`

---

## 5. Lista de Verificación — PC Reciente (Navegadores Actuales)

Repetir el recorrido principal (Login → Dashboard → Catálogo → Préstamos → Devoluciones → Solicitudes → Usuarios → Carga masiva Excel) para confirmar ausencia de regresiones por `target: ['chrome109', 'firefox115']`:

- [ ] Google Chrome (actual) — Consola limpia / Sin regresiones
- [ ] Microsoft Edge (actual) — Consola limpia / Sin regresiones
- [ ] Mozilla Firefox (actual) — Consola limpia / Sin regresiones
