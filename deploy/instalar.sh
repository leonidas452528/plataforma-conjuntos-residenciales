#!/usr/bin/env bash
# Instala la plataforma en un servidor Ubuntu 24.04 limpio. Se puede volver a ejecutar sin romper nada.
#   sudo bash instalar.sh DOMINIO paquete-conjuntos.tar.gz
#   DOMINIO: conjuntos.midominio.com  (o "auto" para usar IP.sslip.io, sin comprar dominio)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Ejecútalo con sudo."; exit 1; }
DOMINIO="${1:-}"; PAQUETE="${2:-}"
[ -n "$DOMINIO" ] && [ -f "$PAQUETE" ] || { echo "Uso: sudo bash instalar.sh DOMINIO paquete.tar.gz"; exit 1; }
if [ "$DOMINIO" = "auto" ]; then
  IP=$(curl -fsS https://api.ipify.org); DOMINIO="${IP//./-}.sslip.io"
fi
export DEBIAN_FRONTEND=noninteractive

echo "==> Paquetes del sistema"
apt-get update -y
apt-get install -y --no-install-recommends postgresql python3-venv python3-pip curl rsync ufw caddy \
    libreoffice-writer fonts-liberation fonts-carlito unattended-upgrades

echo "==> Usuario y carpetas"
id conjuntos >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/conjuntos --shell /usr/sbin/nologin conjuntos
mkdir -p /opt/conjuntos /var/lib/conjuntos
TMP=$(mktemp -d); tar -xzf "$PAQUETE" -C "$TMP"
# código nuevo; los archivos de los residentes que ya existan en el servidor NO se tocan
rsync -a --exclude 'uploads' --exclude 'correo' --exclude '.secret' --exclude 'db.dump' "$TMP/conjuntos/" /opt/conjuntos/ 2>/dev/null \
  || cp -a --no-clobber "$TMP/conjuntos/." /opt/conjuntos/
mkdir -p /opt/conjuntos/uploads /opt/conjuntos/correo
[ -z "$(ls -A /opt/conjuntos/uploads)" ] && [ -d "$TMP/conjuntos/uploads" ] && cp -a "$TMP/conjuntos/uploads/." /opt/conjuntos/uploads/ || true

echo "==> Entorno de Python"
python3 -m venv /opt/conjuntos/.venv
/opt/conjuntos/.venv/bin/pip install -q -r /opt/conjuntos/requirements.txt

echo "==> Base de datos"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='conjuntos'" | grep -q 1 || sudo -u postgres createuser conjuntos
if ! sudo -u postgres psql -lqt | cut -d'|' -f1 | grep -qw conjuntos; then
  sudo -u postgres createdb -O conjuntos conjuntos
  [ -f "$TMP/conjuntos/db.dump" ] && sudo -u postgres pg_restore -d conjuntos --no-owner --role=conjuntos "$TMP/conjuntos/db.dump" || true
fi
sudo -u conjuntos psql -d conjuntos -q -f /opt/conjuntos/schema.sql 2>&1 | grep -v NOTICE || true
rm -f /opt/conjuntos/db.dump   # nunca dejar el volcado con datos personales suelto en el servidor

echo "==> Servicio"
cat > /etc/conjuntos.env <<ENV
COOKIE_SEGURA=1
SOFFICE_PERFIL=/var/lib/conjuntos/soffice
DATABASE_URL=dbname=conjuntos
ENV
chmod 640 /etc/conjuntos.env; chgrp conjuntos /etc/conjuntos.env
chown -R conjuntos:conjuntos /opt/conjuntos /var/lib/conjuntos
chmod 700 /opt/conjuntos/uploads /opt/conjuntos/correo
cp /opt/conjuntos/deploy/conjuntos.service /etc/systemd/system/conjuntos.service
systemctl daemon-reload; systemctl enable --now conjuntos
sleep 3; curl -fsS http://127.0.0.1:8000/salud >/dev/null && echo "   la aplicación responde"

echo "==> HTTPS y firewall"
sed "s/__DOMINIO__/$DOMINIO/" /opt/conjuntos/deploy/Caddyfile.plantilla > /etc/caddy/Caddyfile
systemctl reload caddy || systemctl restart caddy
if [ "$(cat /sys/class/dmi/id/chassis_asset_tag 2>/dev/null)" = "OracleCloud.com" ]; then
  # Las imágenes de Oracle traen reglas de iptables que rechazan todo menos SSH: se abren 80 y 443 antes del rechazo.
  # Además hay que abrirlos en la "lista de seguridad" de la red virtual, desde la consola web (ver LEEME.md).
  for p in 80 443; do
    iptables -C INPUT -p tcp --dport "$p" -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport "$p" -j ACCEPT
  done
  command -v netfilter-persistent >/dev/null && netfilter-persistent save >/dev/null || echo "   aviso: instala iptables-persistent para que las reglas sobrevivan al reinicio"
else
  ufw allow OpenSSH >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; ufw --force enable >/dev/null
fi

echo "==> Respaldo diario"
install -m 755 /opt/conjuntos/deploy/respaldo.sh /usr/local/bin/respaldo-conjuntos
echo '30 2 * * * root /usr/local/bin/respaldo-conjuntos >> /var/log/respaldo-conjuntos.log 2>&1' > /etc/cron.d/respaldo-conjuntos

rm -rf "$TMP"
echo
echo "Listo. Dirección: https://$DOMINIO"
echo "Siguiente: crea tu usuario con"
echo "  sudo -u conjuntos /opt/conjuntos/.venv/bin/python /opt/conjuntos/auth.py crear TU@CORREO 'Tu nombre' --super"
