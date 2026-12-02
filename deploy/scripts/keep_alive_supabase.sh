#!/usr/bin/env bash
# ==============================================================================
# Keep-Alive semanal para Supabase (Free Plan) - Sistema de Acervo CIU
# Consulta 1 solo libro en Supabase cada sábado para evitar pausa por 7 días
# de inactividad.
# ==============================================================================
set -euo pipefail

ENV_FILE="/home/unipoli_admin/Sistema_de_Acervo/backend/.env"
LOG_DIR="/home/unipoli_admin/logs"
LOG_FILE="${LOG_DIR}/keep_alive_supabase.log"

mkdir -p "$LOG_DIR"

{
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] Ejecutando consulta keep-alive (1 libro) a Supabase..."

  if [ ! -f "$ENV_FILE" ]; then
    echo "[ERROR] No se encontró $ENV_FILE"
    exit 1
  fi

  # Leer credenciales de forma segura desde backend/.env
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a

  RESPONSE=$(curl -sS --max-time 15 -w "\nHTTP_CODE:%{http_code}" \
    "${SUPABASE_URL}/rest/v1/libros?select=id,titulo&limit=1" \
    -H "apikey: ${SUPABASE_SERVICE_ROLE_KEY}" \
    -H "Authorization: Bearer ${SUPABASE_SERVICE_ROLE_KEY}")

  echo "$RESPONSE"
} >> "$LOG_FILE" 2>&1
