"""Importa Azalea a Postgres desde los Excel exportados. Idempotente: se puede repetir.

    python importadores/azalea.py --periodo 2026-08

Fuentes (en datos_origen/):
  Saldos Propietarios ....xlsx   -> unidades + propietario principal
  CxC ... Azalea ....xlsx        -> cartera por rubro (hoja "Saldos Cartera a Publicar") y pagos
  Sheet_Maestro_Azalea.xlsx      -> PQR reales (se omiten las filas de PRUEBA)
Cuando la plataforma lea el Google Sheet en vivo, solo cambia esta capa de entrada.
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

import openpyxl
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import urgencia  # noqa: E402

ORIGEN = Path(__file__).resolve().parent.parent / "datos_origen"
SALDOS = ORIGEN / "Saldos Propietarios Agosto 2026.xlsx"
CXC = ORIGEN / "CxC Administración y Otros CR Azalea Agosto 2026.xlsx"
# el export más reciente del Sheet vivo, si existe; si no, la copia del 5-oct
MAESTRO = max(ORIGEN.glob("Sheet_Maestro_VIVO_*.xlsx"), default=ORIGEN / "Sheet_Maestro_Azalea.xlsx")

APTO = re.compile(r"^\d{4,5}$")  # 1101, 11001: torre + piso + apto de 2 dígitos
RUBROS = {  # columna de la hoja -> columna de cartera_periodo
    "ADMON": "admon", "ANTICIPO": "anticipo", "INTERESES": "intereses",
    "CUOTA EXTRA": "cuota_extra", "RETRO": "retro", "CARGOS JURIDICOS": "cargos_juridicos",
    "MUTA ASAMBLEA": "multa_asamblea", "MUTA CONVIVIENCIA": "multa_convivencia",
    "OTROS CARGOS": "otros", "SALDO": "saldo",
}


def pesos(v):
    """'335998' -> 335998. None si está vacío o ilegible (el llamador decide)."""
    if v is None or str(v).strip() == "":
        return None
    try:
        return int(round(float(str(v).replace("$", "").replace(" ", ""))))
    except ValueError:
        return None


def norm(h):
    return " ".join(str(h or "").replace("\xa0", " ").split()).upper()


def hoja(path, nombre):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    return list(wb[nombre].iter_rows(values_only=True))


def encabezado(filas, buscar):
    """Índice de la primera fila que contiene `buscar` y mapa nombre->columna (primera aparición)."""
    for i, f in enumerate(filas):
        cols = {}
        for j, v in enumerate(f):
            cols.setdefault(norm(v), j)
        if buscar in cols:
            return i, cols
    raise SystemExit(f"No encontré la columna {buscar!r}; ¿cambió el formato del Excel?")


def partir_codigo(codigo):
    torre, resto = codigo[0], codigo[1:]
    return torre, int(resto[:-2]), resto


def direccion(path):
    for f in hoja(path, "CC 1 AL 10")[:15]:
        if f and norm(f[0]) == "DIRECCION:":
            return str(f[1]).strip()
    return None


def importar(db, periodo):
    resumen = {}

    # --- conjunto ---------------------------------------------------------------
    fuente = {"tipo": "excel", "gsheet_id": "1Gm8eO_6JX4tDTADFzA1C1oMYClcdAPh0Cz5LSfynGdE",
              "drive_carpeta": "1gmeZLT4Zlwq8xgACLAbdm74pF5ftPkaY"}
    cid = db.execute(
        """INSERT INTO conjuntos (slug, nombre, nit, ciudad, direccion, correo_admin, fuente, correo_pruebas)
           VALUES ('azalea', 'Conjunto Residencial Azalea V.I.S.-PH', '901.475.028-2',
                   'Santiago de Cali', %s, 'conjunto@ejemplo.test', %s, 'admin@ejemplo.test')
           ON CONFLICT (slug) DO UPDATE SET nombre = EXCLUDED.nombre, nit = EXCLUDED.nit,
                direccion = EXCLUDED.direccion, fuente = EXCLUDED.fuente
           RETURNING id""", (direccion(CXC), json.dumps(fuente))).fetchone()[0]

    # --- unidades + propietario principal --------------------------------------
    filas = hoja(SALDOS, "Sheet1")
    _, c = encabezado(filas, "APTO")
    unidades = []
    for f in filas[1:]:
        codigo = str(f[c["APTO"]] or "").strip()
        if not APTO.match(codigo):
            continue
        torre, piso, numero = partir_codigo(codigo)
        unidades.append((cid, codigo, torre, piso, numero))
    db.cursor().executemany(
        """INSERT INTO unidades (conjunto_id, codigo, torre, piso, numero) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (conjunto_id, codigo) DO UPDATE SET torre = EXCLUDED.torre,
                piso = EXCLUDED.piso, numero = EXCLUDED.numero""", unidades)
    ids = {r[0]: r[1] for r in db.execute("SELECT codigo, id FROM unidades WHERE conjunto_id = %s", (cid,))}

    personas = []
    for f in filas[1:]:
        codigo = str(f[c["APTO"]] or "").strip()
        nombre = " ".join(str(f[c["PROPIETARIO"]] or "").split())
        if codigo in ids and nombre:
            g = lambda k: (str(f[c[k]]).strip() if k in c and f[c[k]] not in (None, "") else None)
            personas.append((cid, ids[codigo], nombre, g("IDENTIFICACION"), g("CORREO"), g("WHATSAPP")))
    db.cursor().executemany(
        """INSERT INTO personas (conjunto_id, unidad_id, rol, principal, nombre, documento, correo, whatsapp)
           VALUES (%s, %s, 'propietario', true, %s, %s, %s, %s)
           ON CONFLICT (unidad_id) WHERE rol = 'propietario' AND principal
           DO UPDATE SET nombre = EXCLUDED.nombre, documento = EXCLUDED.documento,
                correo = EXCLUDED.correo, whatsapp = EXCLUDED.whatsapp""", personas)
    resumen["unidades"] = len(unidades)
    resumen["propietarios"] = len(personas)
    resumen["sin_correo"] = sum(1 for p in personas if not p[4])

    # --- cartera por rubro -------------------------------------------------------
    filas = hoja(CXC, "Saldos Cartera a Publicar")
    h, c = encabezado(filas, "SALDO")
    faltan = [r for r in RUBROS if r not in c]
    if faltan:
        raise SystemExit(f"Faltan columnas en la hoja de cartera: {faltan}")
    carteras, vacios, descuadre = [], [], []
    for f in filas[h + 1:]:
        codigo = str(f[0] or "").strip()
        if codigo not in ids:
            continue
        v = {col: pesos(f[c[nom]]) for nom, col in RUBROS.items()}
        suma = sum(x or 0 for k, x in v.items() if k != "saldo")
        if v["saldo"] is None:  # celda vacía: el saldo es la suma de los rubros (así cuadran las demás)
            vacios.append(codigo)
            v["saldo"] = suma
        elif suma != v["saldo"]:
            descuadre.append(codigo)
        v = {k: (x or 0) for k, x in v.items()}
        carteras.append((cid, ids[codigo], periodo, *v.values()))
    cols = ", ".join(RUBROS.values())
    db.cursor().executemany(
        f"""INSERT INTO cartera_periodo (conjunto_id, unidad_id, periodo, {cols})
            VALUES (%s, %s, %s, {', '.join(['%s'] * len(RUBROS))})
            ON CONFLICT (unidad_id, periodo) DO UPDATE SET
              {', '.join(f'{k} = EXCLUDED.{k}' for k in RUBROS.values())}""", carteras)
    resumen["cartera_filas"] = len(carteras)
    resumen["saldo_calculado_de_rubros"] = vacios
    resumen["saldo_no_cuadra_con_rubros"] = descuadre

    # --- pagos del mes -----------------------------------------------------------
    filas = hoja(CXC, "Pagos")
    h, c = encabezado(filas, "VR PAGO")
    pagos = []
    for f in filas[h + 1:]:
        codigo = str(f[c["APTO"]] or "").strip()
        valor = pesos(f[c["VR PAGO"]])
        if codigo in ids and valor and valor > 0:
            fac = f[c["NO. FACTURA"]] if "NO. FACTURA" in c else None
            pagos.append((cid, ids[codigo], periodo, valor, str(fac) if fac else None))
    db.execute("DELETE FROM pagos WHERE conjunto_id = %s AND periodo = %s AND fuente = 'cxc'", (cid, periodo))
    db.cursor().executemany(
        "INSERT INTO pagos (conjunto_id, unidad_id, periodo, valor, factura, fuente) VALUES (%s, %s, %s, %s, %s, 'cxc')",
        pagos)
    resumen["pagos"] = len(pagos)

    # --- histórico mensual de la contadora (hoja "Informe Cartera") -------------------------
    filas = hoja(CXC, "Informe Cartera")
    meses = None
    for f in filas:
        fechas = [(j, v) for j, v in enumerate(f) if isinstance(v, datetime)]
        if len(fechas) >= 3:  # fila de encabezado con meses; el primer bloque llega hasta que un mes se repite
            vistos, meses = set(), []
            for j, v in fechas:
                if v.date() in vistos:
                    break
                vistos.add(v.date())
                meses.append((j, v.date()))
            break
    historico = []
    for f in filas:
        concepto = str(f[1] or "").strip() if len(f) > 1 else ""
        if meses and concepto and not concepto.upper().startswith(("CARTERA POR MES", "% VAR")):
            for j, mes in meses:
                v = pesos(f[j]) if j < len(f) else None
                if v is not None:
                    historico.append((cid, mes, concepto, v))
    db.cursor().executemany(
        """INSERT INTO cartera_historico (conjunto_id, periodo, concepto, valor) VALUES (%s, %s, %s, %s)
           ON CONFLICT (conjunto_id, periodo, concepto) DO UPDATE SET valor = EXCLUDED.valor""", historico)
    resumen["historico_filas"] = len(historico)

    # --- PQR: el Sheet es la fuente; se omite lo claramente artificial ----------------------
    filas = hoja(MAESTRO, "PQR")
    h, c = encabezado(filas, "NUMERO_RADICADO")
    pqr, omitidas = [], {}

    def omitir(motivo):
        omitidas[motivo] = omitidas.get(motivo, 0) + 1

    for f in filas[h + 1:]:
        g = lambda k: f[c[k]] if k in c else None
        if not g("NUMERO_RADICADO"):
            continue
        asunto = str(g("ASUNTO") or "")
        if "PRUEBA" in f"{asunto} {g('NOMBRE_SOLICITANTE')}".upper():
            omitir("marcadas PRUEBA")
            continue
        if asunto.startswith("Nueva PQR PQR-"):  # el sistema re-registró su propio correo de aviso
            omitir("aviso del propio sistema (bucle de correo)")
            continue
        try:
            codigo = f"{int(float(g('TORRE')))}{int(float(g('APTO')))}"
        except (TypeError, ValueError):
            codigo = None
        if codigo and codigo not in ids:  # p. ej. "torre 5": el conjunto tiene 4 torres
            omitir("unidad que no existe en el conjunto")
            continue
        nivel, motivo = urgencia.evaluar(asunto, g("DESCRIPCION"))
        pqr.append((cid, ids.get(codigo), g("NUMERO_RADICADO"), g("TIPO_PQR"), g("CANAL_RECEPCION"),
                    g("AREA_ASIGNADA"), g("PRIORIDAD"), g("ESTADO") or "Nuevo", asunto, g("DESCRIPCION"),
                    g("NOMBRE_SOLICITANTE"), g("TIMESTAMP_CREACION") or datetime.now(), g("ANS_FECHA_LIMITE"),
                    nivel, motivo))
    db.cursor().executemany(
        """INSERT INTO pqr (conjunto_id, unidad_id, radicado, tipo, canal, area, prioridad, estado, asunto,
                            descripcion, solicitante, creado, fecha_limite, nivel, motivo)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           -- el Sheet solo aporta las PQR nuevas; estado y responsable se gestionan en la plataforma
           ON CONFLICT (conjunto_id, radicado) DO UPDATE SET nivel = EXCLUDED.nivel, motivo = EXCLUDED.motivo""", pqr)
    resumen["fuente_sheet"] = MAESTRO.name
    resumen["pqr"] = len(pqr)
    resumen["pqr_omitidas"] = omitidas
    return resumen


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--periodo", required=True, help="AAAA-MM de la cartera, p. ej. 2026-08")
    a = ap.parse_args()
    with psycopg.connect(os.environ.get("DATABASE_URL", "dbname=conjuntos")) as db:
        for k, v in importar(db, date.fromisoformat(a.periodo + "-01")).items():
            print(f"{k:28} {v}")
