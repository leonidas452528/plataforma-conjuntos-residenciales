#!/usr/bin/env bash
# Control local de la plataforma:  ./conjuntos.sh iniciar | detener | estado | respaldo | logs
set -u
RAIZ="$(cd "$(dirname "$0")" && pwd)"
LOG="$RAIZ/logs"; mkdir -p "$LOG"
NGROK="${NGROK:-$HOME/anpr/bin/ngrok}"
PUERTO=8000

web_activa()  { curl -fs -o /dev/null --max-time 3 "http://127.0.0.1:$PUERTO/salud"; }
ngrok_activo() { pgrep -f "ngrok http $PUERTO" >/dev/null; }

case "${1:-estado}" in
iniciar)
  pg_isready -q || { echo "Postgres apagado: sudo systemctl start postgresql"; exit 1; }
  if web_activa; then echo "web: ya estaba activa"; else
    cd "$RAIZ" && COOKIE_SEGURA=1 nohup .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port $PUERTO \
      --proxy-headers --forwarded-allow-ips 127.0.0.1 --log-level warning >>"$LOG/web.log" 2>&1 &
    for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 1; web_activa && break; done
    web_activa && echo "web: activa en http://127.0.0.1:$PUERTO" || { echo "web: NO arrancó, mira logs/web.log"; exit 1; }
  fi
  if [ "${2:-}" = "sin-tunel" ]; then exit 0; fi
  if ngrok_activo; then echo "túnel: ya estaba activo"; else
    # el proxy del sistema rompe ngrok: se lanza sin variables de proxy
    cd "$RAIZ" && env -u HTTPS_PROXY -u HTTP_PROXY -u https_proxy -u http_proxy -u ALL_PROXY -u all_proxy \
      nohup "$NGROK" http $PUERTO --traffic-policy-file .ngrok-policy.yml --log stdout --log-format logfmt \
      >>"$LOG/ngrok.log" 2>&1 &
    sleep 4; ngrok_activo && echo "túnel: activo (URL del dominio de ngrok configurado)" || echo "túnel: NO arrancó, mira logs/ngrok.log"
  fi ;;
detener)
  pkill -f "ngrok http $PUERTO" && echo "túnel: detenido"
  fuser -k $PUERTO/tcp 2>/dev/null && echo "web: detenida" ;;
estado)
  pg_isready -q && echo "postgres: activo" || echo "postgres: APAGADO"
  web_activa && echo "web: activa" || echo "web: APAGADA"
  ngrok_activo && echo "túnel: activo" || echo "túnel: APAGADO"
  systemctl --user list-timers respaldo-conjuntos.timer --no-pager 2>/dev/null | sed -n 2p ;;
respaldo)
  systemctl --user start respaldo-conjuntos.service && journalctl --user -u respaldo-conjuntos.service --no-pager -n 3 | cut -c1-170 ;;
logs)
  tail -n 30 "$LOG/web.log" "$LOG/ngrok.log" 2>/dev/null ;;
*) echo "uso: $0 iniciar [sin-tunel] | detener | estado | respaldo | logs"; exit 2 ;;
esac
