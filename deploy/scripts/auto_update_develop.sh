#!/usr/bin/env bash
# ==============================================================================
# Auto-actualización diaria desde GitHub (rama develop) - Sistema de Acervo CIU
# Se ejecuta todos los días a las 23:59 vía cron.
# Solo recompila/reinicia servicios si detecta commits nuevos en origin/develop.
# ==============================================================================
set -euo pipefail

APP_DIR="/home/unipoli_admin/Sistema_de_Acervo"
LOG_DIR="/home/unipoli_admin/logs"
LOG_FILE="${LOG_DIR}/auto_deploy.log"

mkdir -p "$LOG_DIR"

{
  echo "============================================================"
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] Verificando actualizaciones en origin/develop..."

  cd "$APP_DIR"

  # Limpiar cambios locales menores en package-lock o permisos/EOL en scripts
  git checkout -- frontend/package-lock.json deploy/scripts/ 2>/dev/null || true

  if ! git fetch origin develop; then
    echo "[ERROR] No se pudo conectar con GitHub (git fetch falló)."
    exit 1
  fi

  LOCAL_REV=$(git rev-parse HEAD)
  REMOTE_REV=$(git rev-parse origin/develop)

  if [ "$LOCAL_REV" = "$REMOTE_REV" ]; then
    echo "[OK] Ya está al día en $LOCAL_REV. Sin cambios nuevos."
    exit 0
  fi

  echo "[INFO] Nuevos cambios detectados: $LOCAL_REV -> $REMOTE_REV"
  CHANGED_FILES=$(git diff --name-only "$LOCAL_REV" "$REMOTE_REV")
  echo "$CHANGED_FILES"

  git pull origin develop --ff-only

  # Si hubo cambios en backend, reiniciar servicio FastAPI
  if echo "$CHANGED_FILES" | grep -q "^backend/"; then
    echo "[INFO] Cambios en backend detectados. Verificando dependencias y reiniciando..."
    if echo "$CHANGED_FILES" | grep -q "^backend/requirements.txt"; then
      "$APP_DIR/backend/.venv/bin/pip" install -r "$APP_DIR/backend/requirements.txt"
    fi
    sudo -n systemctl restart acervo-backend.service
    echo "[OK] acervo-backend.service reiniciado."
  fi

  # Si hubo cambios en frontend, compilar y recargar Nginx
  if echo "$CHANGED_FILES" | grep -q "^frontend/"; then
    echo "[INFO] Cambios en frontend detectados. Compilando con Vite..."
    cd "$APP_DIR/frontend"
    if echo "$CHANGED_FILES" | grep -q "^frontend/package.json"; then
      npm install
    fi
    npm run build
    sudo -n systemctl reload nginx
    echo "[OK] Frontend compilado y Nginx recargado."
  fi

  echo "[OK] Actualización completada correctamente."
} >> "$LOG_FILE" 2>&1
