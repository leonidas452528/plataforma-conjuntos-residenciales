"""Conjunto ficticio para probar formularios, claves y directorio sin tocar los datos reales de Azalea.

    .venv/bin/python crear_conjunto_pruebas.py     # idempotente; imprime los códigos de acceso (solo se ven ahora)
Requiere correo/pruebas.json (copia de correo/azalea.json) para que los correos de prueba salgan.
"""
import asyncio
import secrets

import auth
import constancias
from db import pool, row
from portal import ALFABETO

UNIDADES = [("101", "1", "Ana Prueba Gómez", "3001112233"), ("102", "1", "Luis Ensayo Rojas", "3002223344"),
            ("201", "1", "Marta Demo Pineda", "3003334455"), ("202", "1", "Carlos Simulado Vega", "3004445566")]


async def main():
    await pool.open()
    c = await row("SELECT * FROM conjuntos WHERE slug = 'pruebas'")
    if not c:
        c = await row("""INSERT INTO conjuntos (slug, nombre, ciudad, direccion, correo_admin, umbral_mora, correo_pruebas)
                         VALUES ('pruebas', 'Conjunto de Pruebas (ficticio)', 'Cali', 'Calle 0 # 0-00',
                                 'admin@ejemplo.test', 1000000, 'admin@ejemplo.test') RETURNING *""")
    politica = ("[BORRADOR PARA PRUEBAS — NO ES EL DOCUMENTO OFICIAL]\n\n" + constancias.POLITICA_MODELO.format(
        nombre=c["nombre"], nit="", direccion=c["direccion"], correo=c["correo_admin"]))
    await row("UPDATE conjuntos SET politica_texto = %s, politica_actualizada = now() WHERE id = %s RETURNING id",
              (politica, c["id"]))
    for codigo, torre, nombre, cel in UNIDADES:
        u = await row("""INSERT INTO unidades (conjunto_id, codigo, torre) VALUES (%s, %s, %s)
                         ON CONFLICT (conjunto_id, codigo) DO UPDATE SET torre = EXCLUDED.torre RETURNING id""",
                      (c["id"], codigo, torre))
        await row("""INSERT INTO personas (conjunto_id, unidad_id, rol, principal, nombre, documento, correo, telefono, whatsapp)
                     VALUES (%s, %s, 'propietario', true, %s, %s, %s, %s, %s)
                     ON CONFLICT (unidad_id) WHERE rol = 'propietario' AND principal DO UPDATE SET nombre = EXCLUDED.nombre
                     RETURNING id""", (c["id"], u["id"], nombre, f"9{codigo}000", f"prueba{codigo}@example.com", cel, cel))
    print("Conjunto 'pruebas' listo. Portal del residente: /r/pruebas ; administración: /c/pruebas")
    print("Códigos de acceso (se muestran una sola vez):")
    for codigo, torre, nombre, _ in UNIDADES:
        k = "".join(secrets.choice(ALFABETO) for _ in range(8))
        u = await row("SELECT id FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], codigo))
        await row("""INSERT INTO portal_acceso (unidad_id, conjunto_id, codigo_hash) VALUES (%s, %s, %s)
                     ON CONFLICT (unidad_id) DO UPDATE SET codigo_hash = EXCLUDED.codigo_hash, creado = now(),
                          ultimo_ingreso = NULL RETURNING 1""", (u["id"], c["id"], auth.hashear(k)))
        print(f"  apto {codigo}: {k[:4]}-{k[4:]}")
    await pool.close()

asyncio.run(main())
