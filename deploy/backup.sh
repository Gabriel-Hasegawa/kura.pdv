#!/usr/bin/env bash
# Backup diário PostgreSQL + .env do kura (espelhado em portal.gestao/deploy/backup.sh).
# Retém os últimos 14 dias em ./backups/.
set -euo pipefail

PROJ=$(cd "$(dirname "$0")/.." && pwd)
cd "$PROJ"

DEST="$PROJ/backups"
mkdir -p "$DEST"
chmod 700 "$DEST"

DATA=$(date +%Y%m%d-%H%M%S)
PG_USER=$(grep -E '^PG_USER=' .env | tail -1 | cut -d= -f2-)
PG_USER=${PG_USER:-kura}

# Lista todos os bancos kura_* existentes e gera dump comprimido de cada um
BANCOS=$(docker compose exec -T db psql -U "$PG_USER" -d postgres -tAc "SELECT datname FROM pg_database WHERE datname LIKE 'kura%'")
for DB in $BANCOS; do
  docker compose exec -T db pg_dump -U "$PG_USER" "$DB" | gzip -9 > "$DEST/${DB}-${DATA}.sql.gz"
  chmod 600 "$DEST/${DB}-${DATA}.sql.gz"
done

# Limpa backups com mais de 14 dias
find "$DEST" -name '*.sql.gz' -mtime +14 -delete
echo "$(date -Is) Backup concluído em $DEST"
