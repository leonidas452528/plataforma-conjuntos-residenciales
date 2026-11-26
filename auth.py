"""Contraseñas (scrypt, stdlib) y CLI para crear usuarios.

    python auth.py crear admin@correo.com "Nombre Apellido" --conjunto azalea
    python auth.py crear yo@correo.com "Mi Nombre" --super
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import os

SCRYPT = dict(n=2**14, r=8, p=1)


def hashear(clave: str) -> str:
    sal = os.urandom(16)
    h = hashlib.scrypt(clave.encode(), salt=sal, **SCRYPT)
    return f"scrypt${base64.b64encode(sal).decode()}${base64.b64encode(h).decode()}"


def verificar(clave: str, guardado: str) -> bool:
    try:
        _, sal, h = guardado.split("$")
        calc = hashlib.scrypt(clave.encode(), salt=base64.b64decode(sal), **SCRYPT)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except ValueError:
        return False


def _crear(a):
    import psycopg
    clave = getpass.getpass("Contraseña (mín. 10 caracteres): ")
    if len(clave) < 10:
        raise SystemExit("La contraseña debe tener al menos 10 caracteres.")
    if clave != getpass.getpass("Repítela: "):
        raise SystemExit("No coinciden.")
    with psycopg.connect(os.environ.get("DATABASE_URL", "dbname=conjuntos")) as db:
        uid = db.execute(
            """INSERT INTO usuarios (email, nombre, pass_hash, rol) VALUES (%s, %s, %s, %s)
               ON CONFLICT (lower(email)) DO UPDATE SET pass_hash = EXCLUDED.pass_hash, nombre = EXCLUDED.nombre
               RETURNING id""",
            (a.email, a.nombre, hashear(clave), "super" if a.super else ("operario" if a.operario else "admin"))).fetchone()[0]
        if a.conjunto:
            cid = db.execute("SELECT id FROM conjuntos WHERE slug = %s", (a.conjunto,)).fetchone()
            if not cid:
                raise SystemExit(f"No existe el conjunto '{a.conjunto}'. Impórtalo primero.")
            db.execute("INSERT INTO usuario_conjunto VALUES (%s, %s) ON CONFLICT DO NOTHING", (uid, cid[0]))
    print(f"Usuario {a.email} listo.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("crear")
    c.add_argument("email")
    c.add_argument("nombre")
    c.add_argument("--conjunto")
    c.add_argument("--super", action="store_true", help="ve todos los conjuntos")
    c.add_argument("--operario", action="store_true", help="solo ejecuta rutinas (aseo, vigilancia)")
    c.set_defaults(fn=_crear)
    a = ap.parse_args()
    a.fn(a)
