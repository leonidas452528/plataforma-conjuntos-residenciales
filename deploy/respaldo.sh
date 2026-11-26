#!/usr/bin/env bash
# Respaldo diario: base de datos + archivos de los residentes (firmas, constancias, comprobantes, logo, plantillas).
# Guarda 14 días en /var/backups/conjuntos. Copia SIEMPRE una versión fuera del servidor (ver LEEME.md).
set -euo pipefail
DEST=/var/backups/conjuntos
FECHA=$(date +%F_%H%M)
mkdir -p "$DEST"
sudo -u postgres pg_dump -Fc conjuntos > "$DEST/db_$FECHA.dump"
tar -czf "$DEST/archivos_$FECHA.tar.gz" -C /opt/conjuntos uploads plantillas 2>/dev/null || true
chmod 600 "$DEST"/*
find "$DEST" -type f -mtime +14 -delete
echo "respaldo $FECHA listo en $DEST"
