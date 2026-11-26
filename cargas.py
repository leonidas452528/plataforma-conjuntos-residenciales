"""Lectura tolerante de Excel de cartera.

Recibe un archivo con cualquier orden de columnas o de filas y lo cruza con los residentes ya registrados:
  1. elige la hoja que más se parece a una tabla de cartera (columna de apartamentos que coincide con las
     unidades conocidas + columnas de saldo y rubros);
  2. encuentra la fila de encabezados y reconoce cada columna por su nombre (sinónimos y errores de dedo);
  3. identifica cada apartamento (acepta "1101", "1-101", "TORRE1-APTO101", torre y apto en columnas separadas);
  4. contrasta nombre/cédula con lo registrado y clasifica lo que no cuadra.
No toca la base de datos: devuelve un Resultado que la web muestra como vista previa antes de aplicar.

    python cargas.py        # autoverificación con libros generados en memoria
"""
import csv
import difflib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import openpyxl

RUBROS = ["admon", "anticipo", "intereses", "cuota_extra", "retro", "cargos_juridicos",
          "multa_asamblea", "multa_convivencia", "otros"]
SINONIMOS = {
    "unidad": ["apto", "apartamento", "apt", "unidad", "inmueble", "casa", "apto casa", "no apto", "n apto",
               "id inmueble", "numero apto", "apartamento casa", "ubicacion"],
    "torre": ["torre", "bloque", "manzana", "etapa"],
    "nombre": ["propietario", "nombre", "residente", "titular", "nombre propietario", "nombres", "nombre y apellido",
               "propietario residente", "nombre completo"],
    "documento": ["identificacion", "cedula", "documento", "cc", "nit", "c c", "cedula ciudadania", "no identificacion",
                  "numero identificacion", "numero documento"],
    "saldo": ["saldo", "total", "total a pagar", "deuda", "saldo total", "cartera", "saldo cartera", "total cartera",
              "valor adeudado", "total adeudado", "saldo a pagar", "saldo actual"],
    "admon": ["admon", "administracion", "cuota admon", "cuota administracion", "cuota ordinaria", "cuota",
              "cuota de administracion", "valor administracion"],
    "anticipo": ["anticipo", "saldo a favor", "cruce anticipo", "anticipos"],
    "intereses": ["intereses", "interes", "mora", "intereses de mora", "interes mora"],
    "cuota_extra": ["cuota extra", "extra", "cuota extraordinaria", "extraordinaria", "cuota exta"],
    "retro": ["retro", "retroactivo", "retroactivos"],
    "cargos_juridicos": ["cargos juridicos", "juridicos", "juridico", "cargos", "honorarios", "gastos juridicos"],
    "multa_asamblea": ["multa asamblea", "muta asamblea", "mult asam", "multa asam", "multas asamblea"],
    "multa_convivencia": ["multa convivencia", "muta conviviencia", "muta convivencia", "mult conv", "mukta conv",
                          "multas convivencia", "multa conviviencia"],
    "otros": ["otros", "otros cargos", "otro", "otros conceptos"],
}
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
MAX_FILAS = 6000
NEUTRAS = {"total", "valor", "actual", "pendiente", "general", "neto", "pagar", "a", "de", "del", "la", "el"}


class ErrorCarga(Exception):
    """Mensaje pensado para mostrarse tal cual a la administradora."""


def _n(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


_SIN = {campo: [_n(x) for x in lista] for campo, lista in SINONIMOS.items()}


def _campo(encabezado) -> tuple[str | None, float]:
    h = _n(encabezado)
    if not h or len(h) > 40:
        return None, 0.0
    mejor = (None, 0.0)
    for campo, lista in _SIN.items():
        for s in lista:
            th, ts = set(h.split()), set(s.split())
            if h == s:
                sc = 1.0
            elif th == ts:
                sc = 0.95  # mismas palabras en otro orden
            elif ts <= th and th - ts <= NEUTRAS:
                sc = 0.9   # "deuda total" ≈ "deuda"; pero "saldo anterior a julio" no es "saldo"
            else:
                sc = difflib.SequenceMatcher(None, h, s).ratio()
            if sc > mejor[1]:
                mejor = (campo, sc)
    return (mejor[0], mejor[1]) if mejor[1] >= 0.84 else (None, mejor[1])


def a_pesos(v) -> int | None:
    """'335998' / '$ 1.234.567' / '1.234.567,00' / '(500.000)' / 1234.0  →  entero en pesos; None si no es número."""
    if v is None or isinstance(v, (bool, date)):
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    s = str(v).strip().replace("$", "").replace(" ", "").replace("\xa0", "")
    if not s or s in ("-", "–", "—"):
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-") or s.endswith("-")
    s = s.strip("()-–")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        partes = s.split(",")
        s = s.replace(",", "") if len(partes) > 2 or len(partes[-1]) == 3 else s.replace(",", ".")
    elif "." in s:
        partes = s.split(".")
        if len(partes) > 2 or len(partes[-1]) == 3:
            s = s.replace(".", "")
    try:
        x = int(round(float(s)))
    except ValueError:
        return None
    return -x if neg else x


def _candidatos(valor, torre) -> list[str]:
    """Formas posibles de nombrar el apartamento, de la más a la menos literal."""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    sn = re.sub(r"\s+", "", str(valor or "")).upper()
    if not sn:
        return []
    cand = [sn]
    m = re.search(r"TORRE\D*(\d+).*?(?:APTO|APT|CASA|APARTAMENTO)\D*(\d+)", sn)
    if m:
        cand.append(m.group(1) + m.group(2))
    m = re.fullmatch(r"(\d+)[-/.](\d+)", sn)
    if m:
        cand.append(m.group(1) + m.group(2))
    t = re.sub(r"\D", "", str(torre or "")) if torre not in (None, "") else ""
    solo = re.sub(r"\D", "", sn)
    if t and solo:
        cand.append(t + solo)
    if solo:
        cand.append(solo)
    return list(dict.fromkeys(cand))


def _tokens(s) -> set[str]:
    return {t for t in _n(s).split() if len(t) > 1}


def _digitos(s) -> str:
    d = re.sub(r"\D", "", str(s or ""))
    return d.lstrip("0")


def _misma_persona(nombre_a, doc_a, nombre_b, doc_b) -> bool | None:
    """True/False si hay con qué comparar; None si no hay datos de ambos lados."""
    da, db = _digitos(doc_a), _digitos(doc_b)
    if len(da) >= 5 and len(db) >= 5:
        return da == db
    ta, tb = _tokens(nombre_a), _tokens(nombre_b)
    if ta and tb:
        return len(ta & tb) / min(len(ta), len(tb)) >= 0.5
    return None


@dataclass
class Fila:
    excel: int
    codigo: str
    unidad_id: int
    saldo: int
    rubros: dict
    nombre: str = ""


@dataclass
class Novedad:
    tipo: str          # ver GRAVEDAD
    excel: int | None  # fila del Excel (1 = primera)
    codigo: str
    detalle: str
    sugerencia: str = ""


GRAVEDAD = {
    "unidad_desconocida": "bloquea", "cambio_de_unidad": "bloquea", "unidad_duplicada": "bloquea",
    "saldo_ilegible": "bloquea", "propietario_distinto": "aviso", "saldo_calculado": "aviso",
    "saldo_no_cuadra": "aviso", "ausente": "info",
}


@dataclass
class Resultado:
    hoja: str = ""
    hojas: list = field(default_factory=list)       # [{nombre, filas, cobertura}]
    fila_encabezado: int = 0
    columnas: dict = field(default_factory=dict)     # campo → texto del encabezado
    filas: list = field(default_factory=list)        # Fila: se pueden aplicar
    novedades: list = field(default_factory=list)
    ausentes: list = field(default_factory=list)     # códigos conocidos que no vienen en el archivo
    periodo_sugerido: date | None = None
    total_filas: int = 0

    def por_gravedad(self, g):
        return [n for n in self.novedades if GRAVEDAD[n.tipo] == g]


# --- lectura del archivo --------------------------------------------------------------
def _leer_hojas(ruta: Path) -> dict[str, list[tuple]]:
    suf = ruta.suffix.lower()
    if suf == ".csv":
        txt = ruta.read_bytes().decode("utf-8-sig", errors="replace")
        dialecto = csv.Sniffer().sniff(txt[:4000], delimiters=",;\t") if txt.strip() else csv.excel
        return {"csv": [tuple(r) for r in csv.reader(io.StringIO(txt), dialecto)][:MAX_FILAS]}
    if suf not in (".xlsx", ".xlsm"):
        raise ErrorCarga("Sube el archivo en formato .xlsx (en Excel: Archivo → Guardar como → Libro de Excel).")
    try:
        with zipfile.ZipFile(ruta) as z:  # defensa contra "zip bombs": el libro no debería inflar tanto
            if sum(i.file_size for i in z.infolist()) > 150_000_000:
                raise ErrorCarga("El archivo es demasiado grande para procesarlo.")
        wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    except ErrorCarga:
        raise
    except Exception as e:  # noqa: BLE001  (archivo dañado, no es un zip, etc.)
        raise ErrorCarga("No pude abrir el archivo: no parece un libro de Excel válido.") from e
    hojas = {}
    for ws in wb.worksheets:
        filas = []
        for i, r in enumerate(ws.iter_rows(values_only=True)):
            if i >= MAX_FILAS:
                break
            filas.append(tuple(r))
        hojas[ws.title] = filas
    return hojas


def _encabezado(filas):
    """(puntaje, índice de fila, {campo: columna}) de la fila que mejor parece encabezado."""
    mejor = (-1.0, None, {})
    for i, f in enumerate(filas[:40]):
        cols = {}
        for j, v in enumerate(f):
            if isinstance(v, str):
                c, sc = _campo(v)
                if c and c not in cols:  # ante repetidos (bloques por mes) manda la primera aparición
                    cols[c] = (j, sc)
        if "unidad" in cols:
            puntaje = sum(sc for _, sc in cols.values()) + (2 if "saldo" in cols else 0)
            if puntaje > mejor[0]:
                mejor = (puntaje, i, {c: j for c, (j, _) in cols.items()})
    return mejor


def _periodo(filas, hasta) -> date | None:
    for f in filas[:max(hasta, 12)]:
        for v in f:
            if isinstance(v, datetime):
                return date(v.year, v.month, 1)
            if isinstance(v, str):
                m = re.search(r"(" + "|".join(MESES) + r")\D{0,12}(20\d\d)", _n(v))
                if m:
                    return date(int(m.group(2)), MESES.index(m.group(1)) + 1, 1)
    return None


def _cobertura(filas, i, cols, conocidas) -> float:
    ok = tot = 0
    for f in filas[i + 1:i + 1 + 400]:
        v = f[cols["unidad"]] if cols["unidad"] < len(f) else None
        if v in (None, ""):
            continue
        tot += 1
        t = f[cols["torre"]] if "torre" in cols and cols["torre"] < len(f) else None
        ok += any(c in conocidas for c in _candidatos(v, t))
    return ok / tot if tot else 0.0


def analizar(ruta: Path, conocidas: dict, hoja: str | None = None) -> Resultado:
    """`conocidas`: {codigo: {"id", "nombre", "documento"}} de las unidades del conjunto."""
    hojas = _leer_hojas(ruta)
    candidatas = []
    for nombre, filas in hojas.items():
        pt, i, cols = _encabezado(filas)
        if i is None or "saldo" not in cols and len(set(cols) & set(RUBROS)) < 2:
            continue
        cob = _cobertura(filas, i, cols, conocidas)
        pista = 0.02 if re.search(r"publicar|saldo|cartera|moros", _n(nombre)) else 0
        candidatas.append((cob + pista + pt / 1000, nombre, i, cols, cob, len(filas)))
    if not candidatas:
        raise ErrorCarga("No encontré una tabla de cartera: busco una fila de encabezados con la columna de "
                         "apartamento y la de saldo (o los rubros de la cuenta de cobro).")
    candidatas.sort(reverse=True)
    elegida = next((c for c in candidatas if c[1] == hoja), candidatas[0])
    _, nombre, i, cols, cob, _n_filas = elegida
    if cob < 0.30:
        raise ErrorCarga("La hoja '%s' parece una tabla de cartera, pero menos del 30 %% de sus apartamentos "
                         "coincide con los registrados en el conjunto. ¿Es el archivo de otro conjunto?" % nombre)
    filas = hojas[nombre]
    res = Resultado(hoja=nombre, fila_encabezado=i + 1,
                    hojas=[{"nombre": c[1], "cobertura": round(c[4] * 100), "filas": c[5]} for c in candidatas],
                    periodo_sugerido=_periodo(filas, i + 1))
    res.columnas = {c: str(filas[i][j]).strip() for c, j in cols.items()}

    por_documento = {_digitos(v["documento"]): k for k, v in conocidas.items() if len(_digitos(v["documento"])) >= 5}
    vistos: dict[str, list[int]] = {}
    pendientes = []
    for k, f in enumerate(filas[i + 1:], start=i + 2):
        g = lambda campo, f=f: (f[cols[campo]] if campo in cols and cols[campo] < len(f) else None)  # f=f: ligar ahora
        v = g("unidad")
        if v in (None, "") or "total" in _n(v):
            continue
        res.total_filas += 1
        cand = _candidatos(v, g("torre"))
        codigo = next((c for c in cand if c in conocidas), None)
        pendientes.append((k, codigo, str(v).strip(), g, cand))
        if codigo:
            vistos.setdefault(codigo, []).append(k)

    for k, codigo, crudo, g, cand in pendientes:
        nombre_f, doc_f = str(g("nombre") or "").strip(), g("documento")
        if codigo is None:
            # no existe ese apartamento: ¿la misma persona figura en otra unidad? (cambio de torre/apto)
            otro = por_documento.get(_digitos(doc_f)) if len(_digitos(doc_f)) >= 5 else None
            if otro is None and nombre_f:
                tf = _tokens(nombre_f)
                aciertos = [c for c, d in conocidas.items()
                            if tf and _tokens(d["nombre"]) and len(tf & _tokens(d["nombre"])) / min(len(tf), len(_tokens(d["nombre"]))) >= 0.8
                            and len(tf) >= 2]
                otro = aciertos[0] if len(aciertos) == 1 else None
            if otro:
                res.novedades.append(Novedad("cambio_de_unidad", k, crudo,
                                             f"El archivo trae «{crudo}», que no existe, pero {nombre_f or 'este propietario'} "
                                             f"figura registrado en {otro}.",
                                             f"Si la numeración cambió, corrige el apartamento en el registro o en el Excel."))
            else:
                res.novedades.append(Novedad("unidad_desconocida", k, crudo,
                                             f"«{crudo}» no coincide con ningún apartamento del conjunto"
                                             + (f" ({nombre_f})." if nombre_f else "."),
                                             "Revisa que no sea un error de digitación o una unidad nueva."))
            continue
        if len(vistos[codigo]) > 1:
            if k == vistos[codigo][0]:
                res.novedades.append(Novedad("unidad_duplicada", k, codigo,
                                             f"El apartamento {codigo} aparece {len(vistos[codigo])} veces "
                                             f"(filas {', '.join(map(str, vistos[codigo]))}); no se aplicó ninguna.",
                                             "Deja una sola fila por apartamento."))
            continue
        rubros = {r: a_pesos(g(r)) for r in RUBROS if r in cols}
        saldo = a_pesos(g("saldo")) if "saldo" in cols else None
        suma = sum(x or 0 for x in rubros.values())
        if saldo is None:
            if rubros and any(x is not None for x in rubros.values()):
                saldo = suma
                res.novedades.append(Novedad("saldo_calculado", k, codigo,
                                             "El saldo estaba vacío; se calculó sumando los rubros de la fila."))
            else:
                res.novedades.append(Novedad("saldo_ilegible", k, codigo,
                                             "No hay un saldo legible en esta fila.", "Escribe el saldo en el Excel."))
                continue
        elif rubros and len(rubros) >= 3 and all(x is not None for x in rubros.values()) and abs(suma - saldo) > 1:
            res.novedades.append(Novedad("saldo_no_cuadra", k, codigo,
                                         f"El saldo ($ {saldo:,}) no es la suma de sus rubros ($ {suma:,}). "
                                         "Se aplicó el saldo del archivo.".replace(",", ".")))
        quien = conocidas[codigo]
        if _misma_persona(nombre_f, doc_f, quien["nombre"], quien["documento"]) is False:
            res.novedades.append(Novedad("propietario_distinto", k, codigo,
                                         f"En el archivo el apartamento {codigo} figura a nombre de «{nombre_f or doc_f}»; "
                                         f"aquí está registrado «{quien['nombre']}». El saldo sí se aplicó.",
                                         "Si cambió el propietario, actualiza el registro."))
        res.filas.append(Fila(k, codigo, quien["id"], saldo, {r: (x or 0) for r, x in rubros.items()}, nombre_f))

    en_archivo = {f.codigo for f in res.filas} | set(vistos)
    res.ausentes = sorted(set(conocidas) - en_archivo)
    for c in res.ausentes:
        res.novedades.append(Novedad("ausente", None, c, f"El apartamento {c} no viene en el archivo; su saldo no cambia."))
    return res


# --- autoverificación -------------------------------------------------------------------
if __name__ == "__main__":
    import tempfile
    assert a_pesos("$ 1.234.567") == 1234567 and a_pesos("1.234.567,00") == 1234567 and a_pesos("(500.000)") == -500000
    assert a_pesos("335998") == 335998 and a_pesos(1234.0) == 1234 and a_pesos("") is None and a_pesos("abc") is None
    assert a_pesos("1,234,567") == 1234567 and a_pesos("12,5") == 12 or a_pesos("12,5") == 13
    assert _candidatos("TORRE1-APTO101", None)[:2] == ["TORRE1-APTO101", "1101"]
    assert "1101" in _candidatos("101", 1) and "1101" in _candidatos("1-101", None)

    conocidas = {"1101": {"id": 1, "nombre": "Lina Marcela Henao", "documento": "111"},
                 "1102": {"id": 2, "nombre": "Luis Eduardo Cano", "documento": "222"},
                 "2201": {"id": 3, "nombre": "Ana Maria Torres Gil", "documento": "333"},
                 "2202": {"id": 4, "nombre": "Pedro Pablo Ruiz", "documento": "44444"}}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Notas"
    ws.append(["esto no es la tabla"])
    ws2 = wb.create_sheet("Cartera julio")
    ws2.append(["CONJUNTO X", None, None])
    ws2.append(["Saldos a julio 2026"])
    ws2.append(["Deuda total", "Nombre", "Apartamento", "Cédula", "Intereses"])           # orden distinto
    ws2.append(["$ 350.000", "Lina Marcela Henao", "1101", "111", 0])
    ws2.append([1200000, "LUIS E. CANO", 1102.0, None, 12000])
    ws2.append(["(50.000)", "Ana María Torres", "2-201", 333, 0])                        # formato torre-apto
    ws2.append([900000, "Juan Perez", "9999", "777", 0])                                  # no existe
    ws2.append([500000, "Pedro Pablo Ruiz", "2299", "44444", 0])                          # cambió de apto
    ws2.append([700000, "Carlos Nuevo", "1101", "555", 0])                                # duplicado
    ws2.append(["TOTAL", None, "TOTAL", None, None])
    with tempfile.TemporaryDirectory() as d:
        ruta = Path(d) / "x.xlsx"
        wb.save(ruta)
        r = analizar(ruta, conocidas)
    assert r.hoja == "Cartera julio" and r.fila_encabezado == 3
    assert r.periodo_sugerido == date(2026, 7, 1)
    assert {f.codigo: f.saldo for f in r.filas} == {"1102": 1200000, "2201": -50000}, r.filas
    tipos = {n.tipo for n in r.novedades}
    assert {"unidad_desconocida", "cambio_de_unidad", "unidad_duplicada", "ausente"} <= tipos, tipos
    assert any(n.tipo == "cambio_de_unidad" and "2202" in n.detalle for n in r.novedades)
    assert r.ausentes == ["2202"]
    print("cargas.py: autoverificación ok")
