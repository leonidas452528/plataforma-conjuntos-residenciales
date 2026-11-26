"""Directorio de propietarios y residentes: tablero, Excel descargable y copia en Google Drive.

Una fila por apartamento, con lo que firmó el propietario en su registro vigente y, si todavía no se ha registrado,
con lo que vino de la lista de cartera (marcado «sin registro»). El mismo libro trae la hoja «Cartera_base» con la
estructura de la plantilla de cartera y los propietarios ya cargados, y «Conciliacion», que marca lo que no cuadra
entre la lista de la contadora y los registros.

    python directorio.py azalea          # genera el Excel y lo sube a Drive (lo usa el respaldo nocturno)
    python directorio.py azalea --local  # solo lo escribe en docs/
"""
import asyncio
import io
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from comun import RAIZ, conjunto_de, pagina, usuario_actual
from db import pool, row, rows

router = APIRouter()
RCLONE = os.environ.get("RCLONE", str(Path.home() / ".local/bin/rclone"))
CARPETA_DRIVE = "Directorio residentes (privado)"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def partir_nombre(completo: str) -> tuple[str, str]:
    """Nombres y apellidos de un nombre completo. Heurística colombiana: 4+ palabras → 2 nombres y el resto apellidos;
    3 → 1 nombre y 2 apellidos; 2 → nombre y apellido. El formulario guarda un solo campo, por eso es aproximado."""
    t = (completo or "").split()
    if len(t) <= 1:
        return " ".join(t), ""
    corte = 1 if len(t) in (2, 3) else 2
    return " ".join(t[:corte]).title(), " ".join(t[corte:]).title()


def _tokens(s) -> set:
    t = unicodedata.normalize("NFKD", (s or "").lower())
    return {w for w in re.findall(r"[a-z]+", "".join(c for c in t if not unicodedata.combining(c))) if len(w) > 2}


def mismo_nombre(a, b) -> bool | None:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return None
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.5


async def cargar(cid: int) -> list[dict]:
    """Una fila por apartamento con todo lo que se sabe. Las consultas son del conjunto completo (≈300 unidades)."""
    base = await rows(
        """SELECT u.id, u.codigo, u.torre,
                  p.nombre AS n_cartera, p.documento AS d_cartera, p.correo AS c_cartera,
                  p.telefono AS t_cartera, p.whatsapp AS w_cartera,
                  a.creado AS clave_emitida, a.ultimo_ingreso
           FROM unidades u
           LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
           LEFT JOIN portal_acceso a ON a.unidad_id = u.id
           WHERE u.conjunto_id = %s ORDER BY u.torre, u.codigo""", (cid,))
    regs = await rows(
        """SELECT unidad_id, tipo, radicado, creado, datos, estado_envio, confirmado
           FROM registros WHERE conjunto_id = %s AND vigente""", (cid,))
    carteras = await rows(
        """SELECT unidad_id, periodo, saldo FROM (
               SELECT unidad_id, periodo, saldo, row_number() OVER (PARTITION BY unidad_id ORDER BY periodo DESC) AS k
               FROM cartera_periodo WHERE conjunto_id = %s) t WHERE k <= 2 ORDER BY unidad_id, periodo DESC""", (cid,))
    por_u: dict = {}
    for r in regs:
        por_u.setdefault(r["unidad_id"], {})[r["tipo"]] = r
    saldos: dict = {}
    for r in carteras:
        saldos.setdefault(r["unidad_id"], []).append(r)
    out = []
    for b in base:
        prop = por_u.get(b["id"], {}).get("propietario")
        res = por_u.get(b["id"], {}).get("residente")
        d = prop["datos"] if prop else {}
        p0 = (d.get("personas") or [{}])[0] if prop else {}
        nombre = p0.get("nombre") or b["n_cartera"] or ""
        nombres, apellidos = partir_nombre(nombre)
        s = saldos.get(b["id"], [])
        out.append({
            "unidad_id": b["id"], "apto": b["codigo"], "torre": b["torre"], "registrado": bool(prop),
            "nombre": nombre, "nombres": nombres, "apellidos": apellidos,
            "tipo_doc": p0.get("tipo_doc", ""), "documento": p0.get("identificacion") or b["d_cartera"] or "",
            "correo": p0.get("correo") or b["c_cartera"] or "", "telefono": p0.get("telefono") or b["t_cartera"] or "",
            "whatsapp": b["w_cartera"] or "", "direccion": p0.get("direccion", ""), "ciudad": p0.get("ciudad", ""),
            "propietarios": d.get("personas") or [], "reside": d.get("reside_en_el_inmueble", ""),
            "se_arrienda": d.get("se_arrienda", ""), "arrendador": d.get("arrendador") or {},
            "emergencia": d.get("emergencia") or {}, "servicios": d.get("servicios") or {},
            "parqueaderos": d.get("parqueaderos") or [], "depositos": d.get("depositos") or [],
            "apto_matricula": d.get("apto_matricula", ""), "apto_chip": d.get("apto_chip", ""),
            "radicado": prop["radicado"] if prop else "", "fecha_registro": prop["creado"] if prop else None,
            "envio": prop["estado_envio"] if prop else "", "confirmado": prop["confirmado"] if prop else None,
            "res": res["datos"] if res else None, "res_radicado": res["radicado"] if res else "",
            "n_cartera": b["n_cartera"] or "", "clave_emitida": b["clave_emitida"], "ultimo_ingreso": b["ultimo_ingreso"],
            "saldo": s[0]["saldo"] if s else None, "periodo": s[0]["periodo"] if s else None,
            "saldo_ant": s[1]["saldo"] if len(s) > 1 else None,
        })
    return out


# --- Excel -----------------------------------------------------------------------------------
def _hoja(wb, titulo, cabeza, filas, anchos=None):
    ws = wb.create_sheet(titulo)
    ws.append(cabeza)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3B2D")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for f in filas:
        ws.append(f)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(cabeza, 1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = (anchos or {}).get(h, max(12, min(34, len(h) + 4)))
    return ws


def construir_excel(c: dict, filas: list[dict]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    fecha = lambda d: d.astimezone().strftime("%Y-%m-%d %H:%M") if d else ""
    _hoja(wb, "Propietarios",
          ["Torre", "Apto", "Estado_Registro", "Nombres", "Apellidos", "Nombre_Completo", "Tipo_Doc", "Identificacion",
           "Correo", "Telefono", "WhatsApp", "Direccion", "Ciudad", "Reside_Inmueble", "Se_Arrienda", "Arrendador_Nombre",
           "Arrendador_Telefono", "Arrendador_Correo", "Emergencia_Nombre", "Emergencia_Movil", "Emergencia_Correo",
           "Apto_Matricula", "Apto_Chip", "Parqueaderos", "Depositos", "Acueducto_Cuenta", "Energia_Cuenta", "Gas_Cuenta",
           "ID_Registro", "Fecha_Registro", "Estado_Envio", "Acceso_Portal", "Ultimo_Ingreso"],
          [[f["torre"], f["apto"], "Registrado" if f["registrado"] else "Sin registro (dato de cartera)", f["nombres"],
            f["apellidos"], f["nombre"], f["tipo_doc"], f["documento"], f["correo"], f["telefono"], f["whatsapp"],
            f["direccion"], f["ciudad"], f["reside"], f["se_arrienda"], f["arrendador"].get("nombre", ""),
            f["arrendador"].get("telefono", ""), f["arrendador"].get("correo", ""), f["emergencia"].get("nombre", ""),
            f["emergencia"].get("movil", ""), f["emergencia"].get("correo", ""), f["apto_matricula"], f["apto_chip"],
            ", ".join(p.get("id", "") for p in f["parqueaderos"]), ", ".join(p.get("id", "") for p in f["depositos"]),
            f["servicios"].get("acueducto_cuenta", ""), f["servicios"].get("energia_cuenta", ""),
            f["servicios"].get("gas_cuenta", ""), f["radicado"], fecha(f["fecha_registro"]), f["envio"],
            "Con código" if f["clave_emitida"] else "Sin código", fecha(f["ultimo_ingreso"])] for f in filas],
          {"Nombre_Completo": 30, "Correo": 30})
    otros_prop = [[f["torre"], f["apto"], i + 2, p.get("nombre", ""), p.get("tipo_doc", ""), p.get("identificacion", ""),
                   p.get("correo", ""), p.get("telefono", "")]
                  for f in filas for i, p in enumerate(f["propietarios"][1:])]
    _hoja(wb, "Propietarios_Adicionales", ["Torre", "Apto", "N", "Nombre_Completo", "Tipo_Doc", "Identificacion", "Correo",
                                          "Telefono"], otros_prop)
    res = [f for f in filas if f["res"]]
    _hoja(wb, "Residentes",
          ["Torre", "Apto", "Nombres", "Apellidos", "Nombre_Completo", "Tipo_Doc", "Identificacion", "Correo", "Telefono",
           "Uso_Inmueble", "Es_Propietario", "Fecha_Inicio_Arriendo", "Valor_Canon", "Emergencia_Nombre", "Emergencia_Movil",
           "ID_Registro"],
          [[f["torre"], f["apto"], *partir_nombre(p.get("nombre", "")), p.get("nombre", ""), p.get("tipo_doc", ""),
            p.get("identificacion", ""), p.get("correo", ""), p.get("telefono", ""), f["res"].get("uso_inmueble", ""),
            f["res"].get("es_propietario", ""), f["res"].get("fecha_inicio_arriendo", ""), f["res"].get("valor_canon", ""),
            (f["res"].get("emergencia") or {}).get("nombre", ""), (f["res"].get("emergencia") or {}).get("movil", ""),
            f["res_radicado"]] for f in res for p in f["res"].get("personas", [])], {"Nombre_Completo": 30})
    _hoja(wb, "Vehiculos", ["Torre", "Apto", "Tipo", "Placa", "Marca", "Modelo", "Color"],
          [[f["torre"], f["apto"], v.get("tipo", ""), v.get("placa", ""), v.get("marca", ""), v.get("modelo", ""),
            v.get("color", "")] for f in res for v in f["res"].get("vehiculos", [])])
    _hoja(wb, "Mascotas", ["Torre", "Apto", "Tipo", "Nombre", "Raza", "Color", "Sexo", "Edad_Meses"],
          [[f["torre"], f["apto"], m.get("tipo", ""), m.get("nombre", ""), m.get("raza", ""), m.get("color", ""),
            m.get("sexo", ""), m.get("edad_meses", "")] for f in res for m in f["res"].get("mascotas", [])])
    _hoja(wb, "Autorizados", ["Torre", "Apto", "Nombre", "Apellidos", "Identificacion", "Movil", "Parentesco"],
          [[f["torre"], f["apto"], a.get("nombre", ""), a.get("apellidos", ""), a.get("identificacion", ""),
            a.get("movil", ""), a.get("parentesco", "")] for f in res for a in f["res"].get("autorizados", [])])

    # Cartera_base: la misma estructura de la plantilla de cartera, con los propietarios ya cargados
    ws = wb.create_sheet("Cartera_base")
    ws["A1"] = f"{c['nombre']} — Saldos de cartera por concepto"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = "Cartera de (mes y año, en letras):"
    ws["A3"] = "Llena los conceptos; SALDO se calcula solo. El anticipo va en NEGATIVO."
    enc = ["APTO", "PROPIETARIO", "ADMON", "ANTICIPO", "INTERESES", "CUOTA EXTRA", "RETRO", "CARGOS JURIDICOS",
           "MULTA ASAMBLEA", "MULTA CONVIVENCIA", "OTROS CARGOS", "SALDO"]
    for j, t in enumerate(enc, 1):
        k = ws.cell(row=4, column=j, value=t)
        k.font = Font(bold=True, color="FFFFFF")
        k.fill = PatternFill("solid", fgColor="1F3B2D")
    for i, f in enumerate(filas, start=5):
        ws.cell(row=i, column=1, value=int(f["apto"]) if f["apto"].isdigit() else f["apto"])
        ws.cell(row=i, column=2, value=f["nombre"])
        ws.cell(row=i, column=12, value=f"=SUM(C{i}:K{i})")
    ws.column_dimensions["B"].width = 34
    ws.freeze_panes = "C5"

    # Conciliación: lo que no cuadra entre la lista de la contadora y los registros
    cons = []
    for f in filas:
        coincide = mismo_nombre(f["n_cartera"], f["nombre"]) if f["registrado"] else None
        motivo = ("Sin registro del propietario" if not f["registrado"]
                  else "El nombre del registro no coincide con la lista de cartera" if coincide is False else "")
        delta = (f["saldo"] - f["saldo_ant"]) if f["saldo"] is not None and f["saldo_ant"] is not None else None
        cons.append([f["torre"], f["apto"], f["n_cartera"], f["nombre"] if f["registrado"] else "", motivo,
                     f["saldo_ant"], f["saldo"], delta, f["periodo"].strftime("%Y-%m") if f["periodo"] else ""])
    cons.sort(key=lambda r: (r[4] == "", r[1]))
    _hoja(wb, "Conciliacion", ["Torre", "Apto", "Propietario_Segun_Cartera", "Propietario_Segun_Registro", "Observacion",
                               "Saldo_Mes_Anterior", "Saldo_Ultimo_Mes", "Variacion", "Ultimo_Periodo"], cons,
          {"Propietario_Segun_Cartera": 30, "Propietario_Segun_Registro": 30, "Observacion": 44})
    ws = wb.create_sheet("Leeme", 0)
    for linea in (f"Directorio de {c['nombre']} — generado {datetime.now():%Y-%m-%d %H:%M}",
                  "Propietarios: una fila por apartamento (registro vigente; si no hay, el dato de la lista de cartera).",
                  "Nombres/Apellidos: partidos automáticamente del nombre completo; verifica los casos con varios nombres.",
                  "Cartera_base: misma estructura de la plantilla de cartera, con el propietario ya cargado.",
                  "Conciliacion: apartamentos sin registro, nombres que no coinciden y variación del saldo.",
                  "Contiene datos personales (Ley 1581 de 2012): no compartir ni reenviar."):
        ws.append([linea])
    ws.column_dimensions["A"].width = 110
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def subir_a_drive(datos: bytes, slug: str) -> tuple[bool, str]:
    """Copia el libro a Drive con rclone. Nunca lanza: devuelve (ok, mensaje)."""
    if not Path(RCLONE).exists():
        return False, "rclone no está instalado."
    with tempfile.TemporaryDirectory() as d:
        ruta = Path(d) / f"Directorio_{slug}.xlsx"
        ruta.write_bytes(datos)
        try:
            p = await asyncio.create_subprocess_exec(
                RCLONE, "--log-level", "ERROR", "copyto", str(ruta), f"gdrive:{CARPETA_DRIVE}/{ruta.name}",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(p.communicate(), 120)
        except (OSError, asyncio.TimeoutError) as e:
            return False, f"No se pudo subir a Drive: {e}"
    return (p.returncode == 0, "Subido a Drive." if p.returncode == 0 else f"Drive rechazó la subida: {err.decode()[:160]}")


async def sincronizar(c: dict) -> tuple[bool, str]:
    return await subir_a_drive(await asyncio.to_thread(construir_excel, c, await cargar(c["id"])), c["slug"])


def sincronizar_en_segundo_plano(c: dict) -> None:
    """Tras un registro nuevo: refresca la copia de Drive sin hacer esperar a quien llenó el formulario."""
    try:
        asyncio.get_running_loop().create_task(sincronizar(c))
    except RuntimeError:
        pass


# --- pantallas -------------------------------------------------------------------------------
@router.get("/c/{slug}/directorio")
async def tablero(request: Request, q: str = "", torre: str = "", estado: str = "", c=Depends(conjunto_de),
                  u=Depends(usuario_actual)):
    todas = await cargar(c["id"])
    filas = todas
    if q:
        k = q.strip().lower()
        filas = [f for f in filas if k in f["apto"].lower() or k in f["nombre"].lower() or k in f["correo"].lower()
                 or k in f["documento"].lower()]
    if torre:
        filas = [f for f in filas if f["torre"] == torre]
    if estado == "sin":
        filas = [f for f in filas if not f["registrado"]]
    elif estado == "con":
        filas = [f for f in filas if f["registrado"]]
    kpi = {"unidades": len(todas), "registrados": sum(f["registrado"] for f in todas),
           "con_correo": sum(bool(f["correo"]) for f in todas), "con_clave": sum(bool(f["clave_emitida"]) for f in todas),
           "residentes": sum(bool(f["res"]) for f in todas),
           "nombres_distintos": sum(1 for f in todas if f["registrado"] and mismo_nombre(f["n_cartera"], f["nombre"]) is False)}
    return await pagina(request, "directorio.html", u, c, filas=filas[:400], total=len(filas), kpi=kpi, q=q, torre=torre,
                        estado=estado, torres=sorted({f["torre"] for f in todas}),
                        aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/directorio.xlsx")
async def descargar(c=Depends(conjunto_de), u=Depends(usuario_actual)):
    datos = await asyncio.to_thread(construir_excel, c, await cargar(c["id"]))
    return Response(datos, media_type=XLSX, headers={
        "Content-Disposition": f'attachment; filename="Directorio_{c["slug"]}_{datetime.now():%Y-%m-%d}.xlsx"',
        "Cache-Control": "no-store"})


@router.post("/c/{slug}/directorio/drive")
async def a_drive(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    ok, msg = await sincronizar(c)
    request.session["aviso"] = (f"{msg} Carpeta «{CARPETA_DRIVE}» en tu Drive." if ok else msg)
    return RedirectResponse(f"/c/{c['slug']}/directorio", 303)


if __name__ == "__main__":
    async def _main(slug, local):
        await pool.open()
        c = await row("SELECT * FROM conjuntos WHERE slug = %s", (slug,))
        datos = await asyncio.to_thread(construir_excel, c, await cargar(c["id"]))
        if local:
            ruta = RAIZ / "docs" / f"Directorio_{slug}.xlsx"
            ruta.write_bytes(datos)
            print("escrito", ruta)
        else:
            print(await subir_a_drive(datos, slug))
        await pool.close()
    asyncio.run(_main(sys.argv[1], "--local" in sys.argv))
