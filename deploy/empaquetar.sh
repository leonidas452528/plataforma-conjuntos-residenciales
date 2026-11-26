#!/usr/bin/env bash
# Corre en TU computador: arma un solo archivo con el código, la base de datos y los archivos, listo para el servidor.
# El paquete contiene datos personales de los residentes: bórralo después de subirlo al servidor.
set -euo pipefail
cd "$(dirname "$0")/.."
SALIDA="respaldos/paquete-conjuntos-$(date +%F_%H%M).tar.gz"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p respaldos "$TMP/conjuntos"
pg_dump -d conjuntos -Fc -f "$TMP/conjuntos/db.dump"
tar --exclude='.venv' --exclude='__pycache__' --exclude='datos_origen' --exclude='respaldos' --exclude='demo' \
    --exclude='correo' --exclude='.secret' --exclude='.ngrok-policy.yml' --exclude='credenciales_acceso.txt' \
    --exclude='.gitignore' --exclude='.netlify' -cf - . | tar -xf - -C "$TMP/conjuntos"
mkdir -p "$TMP/conjuntos/uploads" "$TMP/conjuntos/correo"
tar -czf "$SALIDA" -C "$TMP" conjuntos
chmod 600 "$SALIDA"
echo "Paquete listo: $SALIDA ($(du -h "$SALIDA" | cut -f1))"
echo "No incluye: la contraseña de Gmail (se vuelve a conectar desde la web), las claves de sesión ni las credenciales de acceso."
