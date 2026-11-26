"""Sección Cartera: carga de Excel (con vista previa y validación), análisis estadístico e informe de cartelera."""
import asyncio
import json
import secrets
from dataclasses import asdict
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse

import cargas
from comun import RAIZ, conjunto_de, elegir_periodo, pagina, plantillas, usuario_actual
from db import pool, row, rows

router = APIRouter()
UPLOADS = RAIZ / "uploads"
MAX_EXCEL = 10 * 1024 * 1024
RANGOS = [(0, "Al día o con saldo a favor"), (1, "Hasta $ 500.000"), (2, "De $ 500.000 a $ 1.000.000"),
          (3, "De $ 1 a $ 3 millones"), (4, "De $ 3 a $ 6 millones"), (5, "Más de $ 6 millones")]


async def _conocidas(c) -> dict:
    return {r["codigo"]: {"id": r["id"], "nombre": r["nombre"] or "", "documento": r["documento"] or ""}
            for r in await rows(
                """SELECT u.codigo, u.id, p.nombre, p.documento FROM unidades u
                   LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
                   WHERE u.conjunto_id = %s""", (c["id"],))}


def _atraso(per):
    hoy = date.today()
    return (hoy.year - per.year) * 12 + hoy.month - per.month if per else None


# ============================ CARGA DE EXCEL ===========================================
@router.get("/c/{slug}/cartera/cargar")
async def cargar_form(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    historial = await rows(
        """SELECT id, periodo, archivo_nombre, estado, resumen, usuario, creado, aplicada
           FROM cargas_cartera WHERE conjunto_id = %s ORDER BY creado DESC LIMIT 15""", (c["id"],))
    return await pagina(request, "cartera_cargar.html", u, c, historial=historial,
                        aviso=request.session.pop("aviso", None), hoy=date.today())


@router.post("/c/{slug}/cartera/cargar")
async def cargar_subir(request: Request, archivo: UploadFile = File(...), mes: str = Form(...),
                       c=Depends(conjunto_de), u=Depends(usuario_actual)):
    def volver(msg):
        request.session["aviso"] = msg
        return RedirectResponse(f"/c/{c['slug']}/cartera/cargar", 303)
    try:
        y, m = mes.split("-")
        periodo = date(int(y), int(m), 1)
    except ValueError:
        return volver("Elige el mes al que corresponde la cartera.")
    nombre = Path(archivo.filename or "cartera.xlsx").name[:120]
    ext = Path(nombre).suffix.lower()
    if ext not in (".xlsx", ".xlsm", ".csv"):
        return volver("Sube el archivo en formato .xlsx (en Excel: Archivo → Guardar como → Libro de Excel).")
    datos = await archivo.read(MAX_EXCEL + 1)
    if not datos or len(datos) > MAX_EXCEL:
        return volver("El archivo está vacío o pesa más de 10 MB.")
    carpeta = UPLOADS / c["slug"] / "cargas"
    carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
    guardado = secrets.token_hex(16) + ext
    (carpeta / guardado).write_bytes(datos)
    try:
        res = await asyncio.to_thread(cargas.analizar, carpeta / guardado, await _conocidas(c))
    except cargas.ErrorCarga as e:
        (carpeta / guardado).unlink(missing_ok=True)
        return volver(str(e))
    r = await row(
        """INSERT INTO cargas_cartera (conjunto_id, periodo, archivo_nombre, archivo, hoja, resumen, novedades, usuario)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (c["id"], periodo, nombre, guardado, res.hoja, json.dumps(_resumen(res)),
         json.dumps([asdict(n) for n in res.novedades]), u["email"]))
    return RedirectResponse(f"/c/{c['slug']}/cartera/cargas/{r['id']}", 303)


def _resumen(res: cargas.Resultado) -> dict:
    return {"hoja": res.hoja, "hojas": res.hojas, "columnas": res.columnas, "fila_encabezado": res.fila_encabezado,
            "filas": res.total_filas, "aplicables": len(res.filas),
            "bloqueadas": len(res.por_gravedad("bloquea")), "avisos": len(res.por_gravedad("aviso")),
            "ausentes": res.ausentes, "periodo_sugerido": res.periodo_sugerido.isoformat() if res.periodo_sugerido else None}


async def _carga(c, ident):
    k = await row("SELECT * FROM cargas_cartera WHERE conjunto_id = %s AND id = %s", (c["id"], ident))
    if not k:
        raise HTTPException(404)
    return k


@router.get("/c/{slug}/cartera/cargas/{ident}")
async def carga_vista(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _carga(c, ident)
    previa = await row("SELECT count(*) AS n FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s",
                       (c["id"], k["periodo"]))
    return await pagina(request, "carga_vista.html", u, c, k=k, r=k["resumen"], nov=k["novedades"],
                        previas=previa["n"], aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/cartera/cargas/{ident}/hoja")
async def carga_hoja(ident: int, hoja: str = Form(...), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _carga(c, ident)
    if k["estado"] == "Vista previa":
        res = await asyncio.to_thread(cargas.analizar, UPLOADS / c["slug"] / "cargas" / k["archivo"],
                                      await _conocidas(c), hoja)
        await row("UPDATE cargas_cartera SET hoja = %s, resumen = %s, novedades = %s WHERE id = %s RETURNING id",
                  (res.hoja, json.dumps(_resumen(res)), json.dumps([asdict(n) for n in res.novedades]), ident))
    return RedirectResponse(f"/c/{c['slug']}/cartera/cargas/{ident}", 303)


@router.post("/c/{slug}/cartera/cargas/{ident}/aplicar")
async def carga_aplicar(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _carga(c, ident)
    destino = RedirectResponse(f"/c/{c['slug']}/cartera/cargas/{ident}", 303)
    if k["estado"] != "Vista previa":
        request.session["aviso"] = "Esta carga ya fue procesada."
        return destino
    # se vuelve a leer el archivo guardado: lo que se aplica es lo que se ve, no una copia vieja
    res = await asyncio.to_thread(cargas.analizar, UPLOADS / c["slug"] / "cargas" / k["archivo"],
                                  await _conocidas(c), k["hoja"])
    if not res.filas:
        request.session["aviso"] = "No hay filas aplicables en este archivo."
        return destino
    presentes = [r for r in cargas.RUBROS if r in res.columnas]
    columnas = ["conjunto_id", "unidad_id", "periodo", "saldo", *presentes]
    sets = ", ".join(f"{col} = EXCLUDED.{col}" for col in ["saldo", *presentes])
    sql = (f"INSERT INTO cartera_periodo ({', '.join(columnas)}) VALUES ({', '.join(['%s'] * len(columnas))}) "
           f"ON CONFLICT (unidad_id, periodo) DO UPDATE SET {sets}")
    lote = [(c["id"], f.unidad_id, k["periodo"], f.saldo, *[f.rubros.get(r, 0) for r in presentes]) for f in res.filas]
    async with pool.connection() as cx, cx.cursor() as cur:  # una transacción: se aplica todo o nada
        await cur.executemany(sql, lote)
        await cur.execute(
            """UPDATE cargas_cartera SET estado = 'Aplicada', aplicada = now(), resumen = %s, novedades = %s
               WHERE id = %s""",
            (json.dumps({**_resumen(res), "aplicadas": len(lote)}), json.dumps([asdict(n) for n in res.novedades]), ident))
    request.session["aviso"] = (f"Cartera de {k['periodo']:%m/%Y} actualizada: {len(lote)} apartamentos."
                                + (f" {len(res.por_gravedad('bloquea'))} filas quedaron sin aplicar por inconsistencias."
                                   if res.por_gravedad("bloquea") else ""))
    return destino


@router.post("/c/{slug}/cartera/cargas/{ident}/descartar")
async def carga_descartar(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _carga(c, ident)
    if k["estado"] == "Vista previa":
        await row("UPDATE cargas_cartera SET estado = 'Descartada' WHERE id = %s RETURNING id", (ident,))
        (UPLOADS / c["slug"] / "cargas" / k["archivo"]).unlink(missing_ok=True)
    request.session["aviso"] = "Carga descartada: no se modificó la cartera."
    return RedirectResponse(f"/c/{c['slug']}/cartera/cargar", 303)


# ============================== ANÁLISIS ===============================================
@router.get("/c/{slug}/cartera/analisis")
async def analisis(request: Request, periodo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, periodos = await elegir_periodo(c, periodo)
    if per is None:
        return await pagina(request, "cartera_analisis.html", u, c, periodo=None, periodos=[])
    a, umbral = (c["id"], per), c["umbral_mora"]
    previo = next((p for p in periodos if p < per), None)
    kpi, top, rangos, torres, hist, pagos, cambios = await asyncio.gather(
        row("""SELECT count(*) AS unidades,
                      count(*) FILTER (WHERE saldo <= 0) AS al_dia,
                      count(*) FILTER (WHERE saldo > 0) AS con_deuda,
                      count(*) FILTER (WHERE saldo >= %s) AS en_mora,
                      coalesce(sum(saldo) FILTER (WHERE saldo > 0), 0) AS por_cobrar,
                      coalesce(sum(saldo) FILTER (WHERE saldo >= %s), 0) AS mora_valor,
                      coalesce(-sum(saldo) FILTER (WHERE saldo < 0), 0) AS a_favor,
                      coalesce(percentile_cont(0.5) WITHIN GROUP (ORDER BY saldo) FILTER (WHERE saldo >= %s), 0) AS mediana_mora,
                      coalesce(avg(saldo) FILTER (WHERE saldo >= %s), 0) AS promedio_mora
               FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s""", (umbral, umbral, umbral, umbral, *a)),
        row("""SELECT coalesce(sum(saldo), 0) AS s FROM (SELECT saldo FROM cartera_periodo
               WHERE conjunto_id = %s AND periodo = %s AND saldo > 0 ORDER BY saldo DESC LIMIT 10) t""", a),
        rows("""SELECT CASE WHEN saldo <= 0 THEN 0 WHEN saldo < 500000 THEN 1 WHEN saldo < 1000000 THEN 2
                            WHEN saldo < 3000000 THEN 3 WHEN saldo < 6000000 THEN 4 ELSE 5 END AS r,
                       count(*) AS n, coalesce(sum(saldo) FILTER (WHERE saldo > 0), 0) AS valor
                FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s GROUP BY 1 ORDER BY 1""", a),
        rows("""SELECT u.torre, count(*) AS unidades, count(*) FILTER (WHERE c.saldo > 0) AS con_deuda,
                       count(*) FILTER (WHERE c.saldo >= %s) AS en_mora,
                       coalesce(sum(c.saldo) FILTER (WHERE c.saldo > 0), 0) AS por_cobrar
                FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
                WHERE c.conjunto_id = %s AND c.periodo = %s GROUP BY u.torre ORDER BY u.torre""", (umbral, *a)),
        rows("SELECT periodo, valor FROM cartera_historico WHERE conjunto_id = %s AND concepto = 'Total' ORDER BY periodo",
             (c["id"],)),
        row("SELECT coalesce(sum(valor), 0) AS v FROM pagos WHERE conjunto_id = %s AND periodo = %s", a),
        row("""SELECT count(*) FILTER (WHERE n.saldo > p.saldo) AS suben,
                      count(*) FILTER (WHERE n.saldo < p.saldo) AS bajan,
                      count(*) FILTER (WHERE p.saldo < %s AND n.saldo >= %s) AS entran_mora,
                      count(*) FILTER (WHERE p.saldo >= %s AND n.saldo < %s) AS salen_mora,
                      coalesce(sum(n.saldo) FILTER (WHERE n.saldo > 0), 0) - coalesce(sum(p.saldo) FILTER (WHERE p.saldo > 0), 0) AS variacion
               FROM cartera_periodo n JOIN cartera_periodo p ON p.unidad_id = n.unidad_id AND p.periodo = %s
               WHERE n.conjunto_id = %s AND n.periodo = %s""", (umbral, umbral, umbral, umbral, previo, *a))
        if previo else asyncio.sleep(0, result=None))
    # tendencia: los totales de la contadora + los cortes cargados que no estén ya en esa serie
    serie = [(h["periodo"], int(h["valor"]), "informe de la contadora") for h in hist]
    nota_corte = None
    for p in reversed(periodos[:6]):
        if p in {s[0] for s in serie}:
            continue
        tot = await row("SELECT coalesce(sum(saldo) FILTER (WHERE saldo > 0), 0) AS t FROM cartera_periodo "
                        "WHERE conjunto_id = %s AND periodo = %s", (c["id"], p))
        igual = next((s for s in serie if s[1] == int(tot["t"])), None)
        if igual:
            nota_corte = (p, igual[0])  # el corte cargado repite el total de otro mes de la serie
        else:
            serie.append((p, int(tot["t"]), "cortes cargados"))
    serie.sort()
    maxv = max((s[1] for s in serie), default=1) or 1
    por_cobrar = int(kpi["por_cobrar"]) or 1
    return await pagina(
        request, "cartera_analisis.html", u, c, periodo=per, periodos=periodos, kpi=kpi, recaudo=pagos["v"],
        concentracion=round(int(top["s"]) * 100 / por_cobrar), pct_mora=round(kpi["en_mora"] * 100 / (kpi["unidades"] or 1)),
        pct_deuda=round(kpi["con_deuda"] * 100 / (kpi["unidades"] or 1)),
        rangos=[{"nombre": n, "n": next((x["n"] for x in rangos if x["r"] == i), 0),
                 "valor": next((x["valor"] for x in rangos if x["r"] == i), 0)} for i, n in RANGOS],
        max_rango=max((x["n"] for x in rangos), default=1) or 1,
        torres=torres, max_torre=max((t["por_cobrar"] for t in torres), default=1) or 1,
        serie=serie, max_serie=maxv, cambios=cambios, previo=previo, nota_corte=nota_corte, atraso=_atraso(per))


# ================================ INFORME ==============================================
@router.get("/c/{slug}/cartera/informe")
async def informe_form(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, periodos = await elegir_periodo(c, "")
    return await pagina(request, "cartera_informe.html", u, c, periodo=per, periodos=periodos, atraso=_atraso(per))


@router.get("/c/{slug}/cartera/informe/ver")
async def informe_ver(request: Request, periodo: str = "", tipo: str = "resumen", minimo: int = 0,
                      confirmo: str = "", mensaje: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    if per is None:
        raise HTTPException(404)
    if tipo == "apartamentos":
        if confirmo != "si":
            raise HTTPException(400, "Falta confirmar la autorización para publicar el listado por apartamento.")
        if _atraso(per) >= 2:
            raise HTTPException(400, "La cartera cargada tiene 2 meses o más de antigüedad: actualízala antes de publicar "
                                     "un listado por apartamento.")
    umbral, a = c["umbral_mora"], (c["id"], per)
    kpi, torres, rangos, pagos = await asyncio.gather(
        row("""SELECT count(*) AS unidades, count(*) FILTER (WHERE saldo > 0) AS con_deuda,
                      count(*) FILTER (WHERE saldo >= %s) AS en_mora,
                      coalesce(sum(saldo) FILTER (WHERE saldo > 0), 0) AS por_cobrar
               FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s""", (umbral, *a)),
        rows("""SELECT u.torre, count(*) AS unidades, count(*) FILTER (WHERE c.saldo > 0) AS con_deuda,
                       count(*) FILTER (WHERE c.saldo >= %s) AS en_mora,
                       coalesce(sum(c.saldo) FILTER (WHERE c.saldo > 0), 0) AS por_cobrar
                FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
                WHERE c.conjunto_id = %s AND c.periodo = %s GROUP BY u.torre ORDER BY u.torre""", (umbral, *a)),
        rows("""SELECT CASE WHEN saldo <= 0 THEN 0 WHEN saldo < 500000 THEN 1 WHEN saldo < 1000000 THEN 2
                            WHEN saldo < 3000000 THEN 3 WHEN saldo < 6000000 THEN 4 ELSE 5 END AS r, count(*) AS n
                FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s GROUP BY 1 ORDER BY 1""", a),
        row("SELECT coalesce(sum(valor), 0) AS v FROM pagos WHERE conjunto_id = %s AND periodo = %s", a))
    lista = []
    if tipo == "apartamentos":
        lista = await rows(
            """SELECT u.codigo, u.torre, c.saldo FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
               WHERE c.conjunto_id = %s AND c.periodo = %s AND c.saldo > 0 AND c.saldo >= %s
               ORDER BY u.torre, u.piso, u.codigo""", (c["id"], per, max(minimo, 1)))
    msg = mensaje.strip()[:240] or ("Ponerse al día con la cuota de administración mantiene la vigilancia, el aseo "
                                    "y el mantenimiento de todos.")
    return plantillas.TemplateResponse(request, "informe_cartelera.html", {
        "c": c, "periodo": per, "tipo": tipo, "kpi": kpi, "torres": torres, "recaudo": pagos["v"], "lista": lista,
        "rangos": [{"nombre": n, "n": next((x["n"] for x in rangos if x["r"] == i), 0)} for i, n in RANGOS],
        "mensaje": msg, "hoy": date.today(), "minimo": minimo,
        "pct_deuda": round(kpi["con_deuda"] * 100 / (kpi["unidades"] or 1)),
        "pct_mora": round(kpi["en_mora"] * 100 / (kpi["unidades"] or 1))})
