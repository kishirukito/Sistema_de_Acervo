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
- El análisis estático de `frontend/src/` y del bundle de producción (`frontend/dist/`) confirmó:
  - **0 ocurrencias** de `AbortSignal.any`, `AbortSignal.timeout`, `structuredClone`, `crypto.randomUUID`, `Object.hasOwn`, `Array.prototype.at`, `.toSorted()`, `.toReversed()`, `.toSpliced()`, `Object.groupBy`, `Promise.withResolvers`, `top-level await`, `color-mix()` o `:has()`.
  - **0 referencias** a `localhost`, `127.0.0.1`, `fonts.googleapis.com` o `fonts.gstatic.com` en `dist/`.
  - **8 fuentes locales** en `dist/fonts/*.woff2` (`inter-latin` y `poppins-latin` en pesos 400, 500, 600 y 700).
  - **`xlsx` separado** en su propio chunk (`dist/assets/xlsx-*.js`), ausente del bundle inicial (`dist/assets/index-*.js`).
- Evitar `plugin-legacy` mantiene el bundle ligero para conexiones lentas y equipos con 4 GB de RAM.

---

## 3. Cómo Abrir y Revisar el Sistema en la PC de la Biblioteca

1. **Abrir el sistema:** ingresar desde **Chrome `109.0.5414.120`** o **Firefox `115 ESR`** a la URL institucional del servidor de la biblioteca (por HTTP/HTTPS servido por Nginx, **no** puertos de desarrollo).
2. **Abrir herramientas de diagnóstico (`F12`):**
   - Pestaña **Console**: confirmar que no existan errores en rojo (`SyntaxError`, `TypeError`, errores de módulos ESM, promesas no capturadas ni recursos `404`).
   - Pestaña **Network** (marcar *Disable cache* solo durante la prueba):
     - Filtrar por `Font` → confirmar que los archivos cargan desde `/fonts/*.woff2` con estado `200` y **0 peticiones** a `fonts.googleapis.com` o `fonts.gstatic.com`.
     - Filtrar por `JS` → confirmar que al navegar entre rutas se descargan los chunks correspondientes bajo demanda, y que `xlsx-*.js` **solo** se descarga al abrir carga masiva o descargar una plantilla.

---

## 4. Lista de Verificación de Solo Lectura (Sin Crear ni Modificar Datos)

> **Regla estricta:** todas las comprobaciones siguientes deben realizarse en modo **solo lectura** con datos reales existentes. **No** crear usuarios, libros, ejemplares, préstamos ni solicitudes de prueba, ni importar archivos Excel sobre la base real.

Ejecutar en **Chrome 109.0.5414.120** y en **Firefox 115 ESR** (en `1366x768` y en una resolución mayor si está disponible):

- [ ] **Login con cuenta existente:** iniciar sesión con una cuenta administrativa o lectora real sin errores en Console.
- [ ] **Dashboard:** confirmar que carga KPIs, gráficas, actividad reciente y alertas con datos reales. Registrar tiempo de primera carga y tiempo de Dashboard.
- [ ] **Catálogo:** navegar, buscar y abrir la vista de detalle de un libro existente (sin crear/editar/eliminar).
- [ ] **Préstamos y Devoluciones:** abrir las listas y verificar que cargan préstamos vigentes/históricos (sin registrar préstamo ni devolución real). Entrar a "Nuevo préstamo" solo para comprobar que cargan usuarios, modalidades y libros.
- [ ] **Solicitudes:** abrir la bandeja de solicitudes y confirmar que carga sin errores (sin aprobar/rechazar/crear).
- [ ] **Usuarios:** abrir la tabla y filtrar/buscar usuarios existentes (sin altas/bajas/ediciones).
- [ ] **Descarga de plantilla Excel (`xlsx` bajo demanda):** abrir el modal de carga masiva, confirmar en Network que se descarga `xlsx-*.js`, y **solo descargar la plantilla** (no subir ni importar archivo).
- [ ] **Carga de fuentes locales:** confirmar en Network que `/fonts/inter-latin-*.woff2` y `/fonts/poppins-latin-*.woff2` cargan con `200` y no hay llamadas externas a Google Fonts.
- [ ] **Revisión visual:** confirmar en `1366x768` que no haya desbordamientos, textos cortados ni saltos de layout.

### Registro de PC reciente (sin regresiones)
- [ ] Google Chrome (actual) — Recorrido de solo lectura sin regresiones
- [ ] Microsoft Edge (actual) — Recorrido de solo lectura sin regresiones
- [ ] Mozilla Firefox (actual) — Recorrido de solo lectura sin regresiones

---

## 5. Qué Hacer si Chrome 109 Falla

1. **Capturar el error exacto:** abrir `F12` → **Console**, tomar captura o copiar el mensaje completo y el archivo/línea del chunk donde ocurrió.
2. **Probar en Firefox 115 ESR:** abrir la misma URL y repetir el paso para confirmar si el fallo es específico de Chrome 109 o general.
3. **Evaluar corrección mínima:**
   - Si falla por una **API web puntual**, añadir únicamente el polyfill mínimo necesario.
   - Solo si el navegador no puede cargar ESM (`<script type="module">` / `import.meta`) se evaluará `@vitejs/plugin-legacy` en un lote separado con autorización explícita.

---

## 6. Cómo Revertir si Algo Falla

En el repositorio, cada lote de optimización tiene un commit independiente y reversible sin perder trabajo previo:

```bash
# Revertir únicamente el último commit sin reescribir historial
git revert <hash-del-commit> --no-edit
```

En el servidor, tras revertir en la rama aprobada, volver a compilar el frontend (`npm run build`) y recargar Nginx sin alterar la base de datos.
