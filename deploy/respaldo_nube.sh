#!/usr/bin/env bash
# Copia CIFRADA de la base a Google Drive (fuera de este equipo). Se cifra aquí con GPG (AES256): Drive solo ve bytes.
# La clave vive en ~/.config/conjuntos/respaldo.clave y NO se sube; sin ella la copia no se puede abrir.
# Autorizar Drive una sola vez:  rclone config create gdrive drive scope=drive.file
# Restaurar:  gpg -d conjuntos_FECHA.tar.gpg > p.tar; tar xf p.tar; xz -dc base_*.sql.xz | psql conjuntos
set -euo pipefail
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
RCLONE="${RCLONE:-$HOME/.local/bin/rclone}"
CLAVE="${CLAVE:-$HOME/.config/conjuntos/respaldo.clave}"
REMOTO="${REMOTO:-gdrive:Respaldos conjuntos}"   # REMOTO=/ruta/local sirve para probar sin Drive
DIAS="${DIAS:-45}"
export RCLONE_LOG_LEVEL=ERROR

[ -s "$CLAVE" ] || { echo "Falta la clave de cifrado $CLAVE" >&2; exit 1; }
if [[ "$REMOTO" == gdrive:* ]]; then
  "$RCLONE" listremotes | grep -qx 'gdrive:' || { echo "Drive sin autorizar: rclone config create gdrive drive scope=drive.file" >&2; exit 2; }
fi

T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
F="$(date +%F)"
pg_dump -d conjuntos | xz -9 > "$T/base_$F.sql.xz"
[ "$(xz -dc "$T/base_$F.sql.xz" | grep -c '^CREATE TABLE')" -ge 20 ] || { echo "RESPALDO SOSPECHOSO: pocas tablas" >&2; exit 1; }
tar -cf "$T/paquete_$F.tar" -C "$T" "base_$F.sql.xz" -C "$RAIZ" plantillas uploads
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$CLAVE" --symmetric --cipher-algo AES256 \
    -o "$T/conjuntos_$F.tar.gpg" "$T/paquete_$F.tar"
# lo que se sube debe poder abrirse con la clave y traer la base
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$CLAVE" -d "$T/conjuntos_$F.tar.gpg" | tar -tf - | grep -q "^base_$F.sql.xz$"

"$RCLONE" copyto "$T/conjuntos_$F.tar.gpg" "$REMOTO/conjuntos_$F.tar.gpg"
"$RCLONE" check "$T" "$REMOTO" --one-way --include "conjuntos_$F.tar.gpg" >/dev/null   # tamaño y hash en el destino
"$RCLONE" delete "$REMOTO" --min-age "${DIAS}d" --include "conjuntos_*.tar.gpg"
echo "$(date '+%F %T') copia nube $F ok: $(du -h "$T/conjuntos_$F.tar.gpg" | cut -f1) -> $REMOTO"
