"""Siembra los catálogos de mantenimiento de Azalea desde el Sheet vivo (tipos de equipo, prioridades, proveedores).
Solo catálogos: omite filas marcadas PRUEBA y los equipos de prueba. Idempotente.

    python importadores/mantenimiento_azalea.py
"""
import os
import sys
from pathlib import Path

import openpyxl
import psycopg

ORIGEN = max((Path(__file__).resolve().parent.parent / "datos_origen").glob("Sheet_Maestro_VIVO_*.xlsx"))


def filas(wb, nombre):
    rows = list(wb[nombre].iter_rows(values_only=True))
    enc = [str(c).strip() if c else "" for c in rows[0]]
    return [dict(zip(enc, r)) for r in rows[1:] if any(c not in (None, "") for c in r)]


def main():
    wb = openpyxl.load_workbook(ORIGEN, read_only=True, data_only=True)
    with psycopg.connect(os.environ.get("DATABASE_URL", "dbname=conjuntos")) as db:
        cid = db.execute("SELECT id FROM conjuntos WHERE slug = 'azalea'").fetchone()[0]
        n = {"tipos": 0, "prioridades": 0, "proveedores": 0}
        for f in filas(wb, "Tipos_Equipo"):
            if "PRUEBA" in str(f["Tipo_Equipo"]).upper():
                continue
            db.execute("""INSERT INTO tipos_equipo (conjunto_id, nombre, frecuencia_dias, descripcion) VALUES (%s,%s,%s,%s)
                          ON CONFLICT (conjunto_id, nombre) DO UPDATE SET frecuencia_dias = EXCLUDED.frecuencia_dias,
                          descripcion = EXCLUDED.descripcion""",
                       (cid, f["Tipo_Equipo"], int(float(f["Frecuencia_Mantenimiento_Dias"])), f["Descripcion"]))
            n["tipos"] += 1
        if not db.execute("SELECT 1 FROM prioridades_mantenimiento WHERE conjunto_id = %s", (cid,)).fetchone():
            for i, f in enumerate(filas(wb, "Tabla_Prioridad_Mantenimiento"), 1):
                db.execute("INSERT INTO prioridades_mantenimiento (conjunto_id, orden, condicion, nivel) VALUES (%s,%s,%s,%s)",
                           (cid, i, f["Condicion"], f["Nivel_Prioridad"]))
                n["prioridades"] += 1
        if not db.execute("SELECT 1 FROM proveedores WHERE conjunto_id = %s", (cid,)).fetchone():
            for f in filas(wb, "Proveedores"):
                if "PRUEBA" in str(f["Nombre"]).upper():
                    continue
                contacto = None if str(f["Contacto"]).lower().startswith("por completar") else f["Contacto"]
                db.execute("""INSERT INTO proveedores (conjunto_id, nombre, tipo_servicio, contacto, contrato_vigente)
                              VALUES (%s,%s,%s,%s,%s)""",
                           (cid, f["Nombre"], f["Tipo_Servicio"], contacto, str(f["Contrato_Vigente"]).lower().startswith(("s", "t"))))
                n["proveedores"] += 1
        # rutinas y protocolos definidos por la administración (se omiten los de prueba)
        import json
        n["rutinas"] = n["protocolos"] = 0
        for f in filas(wb, "Rutinas"):
            if "PRUEBA" in str(f["Nombre_Rutina"]).upper():
                continue
            db.execute("""INSERT INTO rutinas (conjunto_id, codigo, nombre, sector, periodicidad, puntos)
                          VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (conjunto_id, codigo) DO NOTHING""",
                       (cid, f["ID_Rutina"], f["Nombre_Rutina"], f["Sector"], f["Periodicidad"],
                        json.dumps(json.loads(f["Puntos_Control"]), ensure_ascii=False)))
            n["rutinas"] += 1
        for f in filas(wb, "Protocolos"):
            if "PRUEBA" in str(f["Nombre_Protocolo"]).upper():
                continue
            db.execute("""INSERT INTO protocolos (conjunto_id, codigo, nombre, tipo, periodicidad, dias_anticipacion, checklist)
                          VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (conjunto_id, codigo) DO NOTHING""",
                       (cid, f["ID_Protocolo"], f["Nombre_Protocolo"], f["Tipo_Protocolo"].replace("Con_Aprob", "Con_Aprob"),
                        f["Periodicidad"], int(float(f["Dias_Anticipacion_Solicitud"] or 0)),
                        json.dumps(json.loads(f["Checklist_Items"]), ensure_ascii=False)))
            n["protocolos"] += 1
    print("sembrado:", n)


if __name__ == "__main__":
    main()
