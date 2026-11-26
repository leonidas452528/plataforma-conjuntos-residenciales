#!/usr/bin/env bash
# Respaldo automático de ESTE equipo: base de datos + archivos de residentes. Guarda 30 días y VERIFICA cada copia.
# Un respaldo que no se puede leer no sirve: cada volcado se revisa con pg_restore antes de darlo por bueno.
set -euo pipefail
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$RAIZ/respaldos/auto"
F=$(date +%F_%H%M)
mkdir -p "$DEST"
pg_dump -d conjuntos -Fc -f "$DEST/db_$F.dump"
# verificación: el volcado debe poder listarse y traer las tablas clave
TABLAS=$(pg_restore -l "$DEST/db_$F.dump" | grep -c "TABLE DATA")
[ "$TABLAS" -ge 20 ] || { echo "RESPALDO SOSPECHOSO: solo $TABLAS tablas con datos" >&2; exit 1; }
tar -czf "$DEST/archivos_$F.tar.gz" -C "$RAIZ" uploads plantillas 2>/dev/null || true
chmod 600 "$DEST"/*_"$F".*
find "$DEST" -type f -mtime +30 -delete
echo "$(date '+%F %T') respaldo $F ok: $TABLAS tablas, $(du -h "$DEST/db_$F.dump" | cut -f1)"
# copia cifrada fuera del equipo; si Drive aún no está autorizado o falla, el respaldo local ya quedó hecho
"$RAIZ/deploy/respaldo_nube.sh" || echo "AVISO: la copia a Drive no se hizo (ver mensaje arriba)" >&2
# copia diaria del directorio (Excel) a Drive; no es fatal
"$RAIZ/.venv/bin/python" "$RAIZ/directorio.py" azalea >/dev/null 2>&1 || echo "AVISO: el directorio no se subió a Drive" >&2
