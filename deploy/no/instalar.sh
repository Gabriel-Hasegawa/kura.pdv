#!/usr/bin/env bash
# Instalador automatizado do kura em VPS dedicada (PAPEL=no).
# Espelhado em portal.gestao/deploy/no/instalar.sh.
# Pré-requisito: arquivo .env já preenchido na raiz do projeto.
set -euo pipefail

PROJ=$(cd "$(dirname "$0")/../.." && pwd)
cd "$PROJ"

[ -f .env ] || { echo "Erro: crie o arquivo .env antes de rodar deploy/no/instalar.sh"; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "Erro: Docker não instalado nesta VPS."; exit 1; }

# 1. Garante proxy Nginx + Certbot na rede kura-proxy
mkdir -p "$PROJ/deploy/no/proxy/conf.d"
cp -f "$PROJ/deploy/no/proxy/00-acme.conf" "$PROJ/deploy/no/proxy/conf.d/00-acme.conf"
cp -f "$PROJ/deploy/nginx/kura-comum.inc" "$PROJ/deploy/no/proxy/conf.d/kura-comum.inc"
(cd "$PROJ/deploy/no/proxy" && docker compose up -d)

# 2. Sobe db, app e worker com o override de nó dedicado
export COMPOSE_FILE="docker-compose.yml:deploy/no/docker-compose.no.yml"
docker compose up -d --build

# 3. Aplica migrations SQL + seed "Consumidor Final"
docker compose exec -T app python -m app.provision init

# 4. Copia logo local (se existir em ./logo_upload) para dentro do volume /srv/dados/<slug>/
SLUG=$(grep -E '^INSTANCIA=' .env | tail -1 | cut -d= -f2-)
if [ -n "$SLUG" ] && [ -d "$PROJ/logo_upload" ]; then
  docker compose exec -T app mkdir -p "/srv/dados/$SLUG"
  for f in "$PROJ/logo_upload"/*; do
    [ -f "$f" ] && docker cp "$f" "$(docker compose ps -q app):/srv/dados/$SLUG/$(basename "$f")"
  done
fi

# 5. Gera vhost Nginx e solicita certificados Let's Encrypt se DOMINIO_BASE estiver definido
DOM_PDV=$(grep -E '^DOMINIO_PDV=' .env | tail -1 | cut -d= -f2-)
DOM_BASE="${DOM_PDV#pdv.}"
if [ -n "$DOM_BASE" ] && [ "$DOM_BASE" != "$DOM_PDV" ]; then
  CONF_DIR="$PROJ/deploy/no/proxy/conf.d"
  APP_ALIAS=$(grep -E '^APP_ALIAS=' .env | tail -1 | cut -d= -f2-)
  [ -n "$APP_ALIAS" ] && sed "s/kura-web-app:8000/$APP_ALIAS:8000/" "$PROJ/deploy/nginx/kura-comum.inc" > "$CONF_DIR/kura-comum.inc"
  docker exec kura-certbot certbot certonly --webroot -w /var/www/certbot \
    -d "pdv.$DOM_BASE" -d "admin.$DOM_BASE" --cert-name "pdv.$DOM_BASE" \
    --non-interactive --agree-tos --register-unsafely-without-email --keep-until-expiring || \
    echo "Aviso: Certbot não conseguiu emitir SSL agora (verifique se DNS de pdv.$DOM_BASE e admin.$DOM_BASE já aponta para esta VPS)."
  docker compose exec -T app python -m app.ativacao preview "$DOM_BASE" > "$CONF_DIR/kura-instancia.conf"
  docker exec kura-nginx nginx -t && docker exec kura-nginx nginx -s reload || echo "Aviso: ajuste o SSL e recarregue o nginx."
fi

echo "Instalação kura concluída! Acesse https://pdv.$DOM_BASE e https://admin.$DOM_BASE"
