#!/bin/bash
# Ativador de domínios do kura (espelhado em portal.gestao/deploy/ativador.sh).
# Provisiona certificados Let's Encrypt (webroot) para pdv.<dominio> e admin.<dominio>
# e recarrega o Nginx de forma atômica com nginx -t + rollback automático em caso de falha.
set -uo pipefail

PROJ=${PROJ:-/opt/kura}
INSTANCIA=${INSTANCIA:-}
SUF=${INSTANCIA:+-$INSTANCIA}
APP_ALIAS=kura-web-app$SUF
CONF_DIR=${CONF_DIR:-/opt/kura/deploy/no/proxy/conf.d}
CERTS_DIR=${CERTS_DIR:-/var/lib/docker/volumes/kura-proxy_certs/_data}
ESTADO=${ESTADO:-/var/lib/kura-ativador$SUF}
LOG=${LOG:-$PROJ/logs/ativador.log}
NGINX_C=${NGINX_C:-kura-nginx}
CERTBOT_C=${CERTBOT_C:-kura-certbot}
DOCKER=${DOCKER:-docker}

GERADO="$CONF_DIR/kura-instancias$SUF.conf"
INC_DESTINO="$CONF_DIR/kura-comum$SUF.inc"
INC_ORIGEM="$PROJ/deploy/nginx/kura-comum.inc"

mkdir -p "$ESTADO" "$(dirname "$LOG")"
exec 9>"$ESTADO/trava"
flock -n 9 || exit 0

log() { echo "$(date -Is) $*" >> "$LOG"; }

pedir_cert_instancia() {
  local base="$1"
  local pdv="pdv.$base"
  local adm="admin.$base"
  $DOCKER exec "$CERTBOT_C" certbot certonly --webroot -w /var/www/certbot \
    -d "$pdv" -d "$adm" --cert-name "$pdv" \
    --non-interactive --agree-tos --keep-until-expiring >>"$LOG" 2>&1 || return 1
  [ -s "$CERTS_DIR/live/$pdv/fullchain.pem" ]
}

publicar_vhost() {
  local tmp="$ESTADO/kura-instancias.novo" bak="$ESTADO/kura-instancias.anterior"
  [ -f "$INC_DESTINO" ] || { sed "s/kura-web-app:8000/$APP_ALIAS:8000/" "$INC_ORIGEM" > "$INC_DESTINO" && chmod 0644 "$INC_DESTINO"; } || return 1
  (cd "$PROJ" && $DOCKER compose exec -T app python -m app.ativacao vhost) > "$tmp" || { rm -f "$tmp"; return 1; }
  grep -q '^# GERADO pelo ativador kura' "$tmp" || { rm -f "$tmp"; log "vhost recusado sem cabeçalho"; return 1; }
  [ -f "$GERADO" ] && cp -p "$GERADO" "$bak"
  mv -f "$tmp" "$GERADO" && chmod 0644 "$GERADO"
  if ! $DOCKER exec "$NGINX_C" nginx -t >>"$LOG" 2>&1 || ! $DOCKER exec "$NGINX_C" nginx -s reload >>"$LOG" 2>&1; then
    [ -f "$bak" ] && mv -f "$bak" "$GERADO" || rm -f "$GERADO"
    $DOCKER exec "$NGINX_C" nginx -s reload >>"$LOG" 2>&1
    log "rollback executado após falha no nginx -t"
    return 1
  fi
}

if [ "${1:-}" = "--ativar" ] && [ -n "${2:-}" ]; then
  pedir_cert_instancia "$2" && publicar_vhost && log "instância $2 publicada (pdv.$2 e admin.$2)"
else
  publicar_vhost
fi
