"""Administración de conjuntos residenciales. Arranque:  uvicorn app:app --reload"""
import asyncio
import io
import os
import re
import secrets
import time
import unicodedata
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

import auth
import cartas
from alertas import alertas
import formato
from db import pool, row, rows
from comun import (RAIZ, TIPOS_PQR, bloqueado, conjunto_de, crear_pqr, elegir_periodo, fallo, mis_conjuntos,
                   pagina, plantillas, usuario_actual)
from cartera import router as cartera_router
from comunicados import router as comunicados_router
from portal import router as portal_router
from acceso import router as acceso_router
from directorio import router as directorio_router
from mantenimiento import router as mantenimiento_router
from registros import router as registros_router
from rutinas import router as rutinas_router
from protocolos import router as protocolos_router

PAGINA = 50


def _secreto() -> str:
    f = RAIZ / ".secret"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        f.chmod(0o600)
    return f.read_text().strip()


@asynccontextmanager
async def vida(_app):
    await pool.open()
    yield
    await pool.close()


app = FastAPI(lifespan=vida, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=_secreto(), max_age=12 * 3600,
                   same_site="lax", session_cookie="conjuntos",
                   https_only=os.environ.get("COOKIE_SEGURA") == "1")  # =1 cuando se sirve por HTTPS (túnel/hosting)
app.mount("/static", StaticFiles(directory=RAIZ / "static"), name="static")
app.include_router(portal_router)
app.include_router(acceso_router)
app.include_router(directorio_router)
app.include_router(cartera_router)
app.include_router(comunicados_router)
app.include_router(registros_router)
app.include_router(mantenimiento_router)
app.include_router(rutinas_router)
app.include_router(protocolos_router)
@app.get("/salud")
async def salud():
    """Para el monitoreo: responde 200 solo si la base contesta. No devuelve datos."""
    try:
        await row("SELECT 1 AS ok")
    except Exception:  # noqa: BLE001
        raise HTTPException(503)
    return {"estado": "ok"}


@app.get("/login")
async def login_form(request: Request):
    return plantillas.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
async def login(request: Request, email: str = Form(...), clave: str = Form(...)):
    k = f"{request.client.host}|{email.lower()}"
    if bloqueado(k):
        return plantillas.TemplateResponse(request, "login.html", {
            "error": "Demasiados intentos. Espera cinco minutos y vuelve a probar."}, status_code=429)
    u = await row("SELECT id, pass_hash FROM usuarios WHERE lower(email) = lower(%s) AND activo", (email,))
    # verificar siempre (aun sin usuario) para no revelar si el correo existe por el tiempo de respuesta
    ok = await asyncio.to_thread(auth.verificar, clave, u["pass_hash"] if u else auth.hashear("x"))
    if not (u and ok):
        fallo(k)
        return plantillas.TemplateResponse(request, "login.html", {
            "error": "Correo o contraseña incorrectos."}, status_code=401)
    request.session.clear()
    request.session["uid"] = u["id"]
    return RedirectResponse("/", 303)


@app.post("/salir")
async def salir(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/")
async def inicio(u=Depends(usuario_actual)):
    cs = await mis_conjuntos(u)
    if cs and u["rol"] == "operario":
        return RedirectResponse(f"/c/{cs[0]['slug']}/rutinas/ejecutar", 303)
    return RedirectResponse(f"/c/{cs[0]['slug']}" if cs else "/sin-conjuntos", 303)


@app.get("/sin-conjuntos")
async def sin_conjuntos(request: Request, u=Depends(usuario_actual)):
    return await pagina(request, "vacio.html", u)


# --- resumen -----------------------------------------------------------------------
@app.get("/c/{slug}")
async def resumen(request: Request, periodo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, periodos = await elegir_periodo(c, periodo)
    avisos = await alertas(c)
    if per is None:
        return await pagina(request, "resumen.html", u, c, periodo=None, periodos=[], alertas=avisos)
    a, umbral = (c["id"], per), c["umbral_mora"]
    # las consultas son independientes: corren en paralelo, cada una en su conexión del pool
    kpi, torres, rubros, recaudo, mayores = await asyncio.gather(
        row("""SELECT count(*) AS unidades,
                      coalesce(sum(saldo) FILTER (WHERE saldo > 0), 0)       AS por_cobrar,
                      count(*) FILTER (WHERE saldo >= %s)                    AS mora_n,
                      coalesce(sum(saldo) FILTER (WHERE saldo >= %s), 0)     AS mora_valor,
                      coalesce(-sum(saldo) FILTER (WHERE saldo < 0), 0)      AS a_favor
               FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s""", (umbral, umbral, *a)),
        rows("""SELECT u.torre, count(*) AS unidades,
                       coalesce(sum(c.saldo) FILTER (WHERE c.saldo > 0), 0) AS por_cobrar,
                       count(*) FILTER (WHERE c.saldo >= %s)                AS mora_n
                FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
                WHERE c.conjunto_id = %s AND c.periodo = %s GROUP BY u.torre ORDER BY u.torre""",
             (umbral, *a)),
        row("""SELECT sum(admon) AS admon, sum(intereses) AS intereses,
                      sum(cuota_extra) + sum(retro) AS extras_y_retroactivo,
                      sum(cargos_juridicos) AS juridicos,
                      sum(multa_asamblea) + sum(multa_convivencia) AS multas, sum(otros) AS otros
               FROM cartera_periodo WHERE conjunto_id = %s AND periodo = %s AND saldo > 0""", a),
        row("SELECT coalesce(sum(valor), 0) AS v FROM pagos WHERE conjunto_id = %s AND periodo = %s", a),
        _cartera(c, per, "mora", "", "", 0, 8))
    etiquetas = {"admon": "Cuotas de administración", "intereses": "Intereses de mora",
                 "extras_y_retroactivo": "Cuota extra y retroactivo", "juridicos": "Cargos jurídicos",
                 "multas": "Multas", "otros": "Otros cargos"}
    comp = [(etiquetas[k], v) for k, v in rubros.items() if v]
    return await pagina(request, "resumen.html", u, c, periodo=per, periodos=periodos, kpi=kpi, alertas=avisos,
                        torres=torres, comp=comp, recaudo=recaudo["v"],
                        max_torre=max((t["por_cobrar"] for t in torres), default=0) or 1,
                        max_comp=max((v for _, v in comp), default=0) or 1, mayores=mayores["filas"])


# --- cartera -----------------------------------------------------------------------
async def _cartera(c, per, estado, torre, q, off, limite=PAGINA):
    w, p = ["c.conjunto_id = %s", "c.periodo = %s"], [c["id"], per]
    if estado == "mora":
        w.append("c.saldo >= %s"); p.append(c["umbral_mora"])
    elif estado == "aldia":
        w.append("c.saldo < %s"); p.append(c["umbral_mora"])
    if torre:
        w.append("u.torre = %s"); p.append(torre)
    if q:
        w.append("(u.codigo LIKE %s OR p.nombre ILIKE %s)"); p += [q + "%", "%" + q + "%"]
    donde = " AND ".join(w)
    desde = """FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
               LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal"""
    # ponytail: OFFSET sirve a cientos de miles de filas; con más, paginar por llave (saldo, codigo)
    filas, tot = await asyncio.gather(
        rows(f"""SELECT u.codigo, u.torre, p.nombre, p.correo, c.admon, c.intereses,
                        c.cuota_extra + c.retro + c.cargos_juridicos + c.multa_asamblea
                          + c.multa_convivencia + c.otros AS otros, c.saldo
                 {desde} WHERE {donde} ORDER BY c.saldo DESC, u.codigo LIMIT %s OFFSET %s""",
             (*p, limite, off)),
        row(f"SELECT count(*) AS n, coalesce(sum(c.saldo), 0) AS total {desde} WHERE {donde}", p))
    return {"filas": filas, "n": tot["n"], "total": tot["total"]}


@app.get("/c/{slug}/cartera")
async def cartera(request: Request, periodo: str = "", estado: str = "todos", torre: str = "",
                  q: str = "", pag: int = 1, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, periodos = await elegir_periodo(c, periodo)
    estado = estado if estado in ("todos", "mora", "aldia") else "todos"
    q, pag = q.strip()[:60], max(pag, 1)
    datos = await _cartera(c, per, estado, torre, q, (pag - 1) * PAGINA) if per else {"filas": [], "n": 0, "total": 0}
    torres = [r["torre"] for r in await rows(
        "SELECT DISTINCT torre FROM unidades WHERE conjunto_id = %s ORDER BY torre", (c["id"],))]
    ctx = dict(periodo=per, periodos=periodos, estado=estado, torre=torre, q=q, pag=pag,
               torres=torres, paginas=max(-(-datos["n"] // PAGINA), 1), **datos)
    # HTMX pide solo la tabla; navegar directo pide la página completa
    nombre = "_tabla.html" if request.headers.get("HX-Request") else "cartera.html"
    return await pagina(request, nombre, u, c, **ctx)


# --- PQR ---------------------------------------------------------------------------
CANALES_PQR = ["Teléfono", "Presencial", "WhatsApp", "Correo"]
ESTADOS_PQR = ["Nuevo", "En gestión", "Resuelta"]


@app.get("/c/{slug}/pqr")
async def pqr(request: Request, estado: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    filtro, p = "", [c["id"]]
    if estado:
        filtro, p = "AND q.estado = %s", [c["id"], estado]
    # lo abierto primero; dentro de eso, lo urgente primero; luego lo más reciente
    lista, estados = await asyncio.gather(
        rows(f"""SELECT q.radicado, q.tipo, q.prioridad, q.estado, q.asunto, q.descripcion, q.notas,
                        q.solicitante, q.creado, q.fecha_limite, q.nivel, q.motivo, q.responsable, u.codigo
                 FROM pqr q LEFT JOIN unidades u ON u.id = q.unidad_id
                 WHERE q.conjunto_id = %s {filtro}
                 ORDER BY (q.estado = 'Resuelta'), q.nivel DESC, q.creado DESC LIMIT 100""", p),
        rows("SELECT estado, count(*) AS n FROM pqr WHERE conjunto_id = %s GROUP BY estado ORDER BY estado",
             (c["id"],)))
    return await pagina(request, "pqr.html", u, c, lista=lista, estados=estados, estado=estado,
                        aviso=request.session.pop("aviso", None), ahora=datetime.now(timezone.utc))


def _form_nueva(request, u, c, f, error=None):
    return pagina(request, "pqr_nueva.html", u, c, tipos=TIPOS_PQR, canales=CANALES_PQR, f=f, error=error)


@app.get("/c/{slug}/pqr/nueva")
async def pqr_nueva(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await _form_nueva(request, u, c, {"tipo": "Petición", "canal": "Teléfono"})


@app.post("/c/{slug}/pqr/nueva")
async def pqr_crear(request: Request, tipo: str = Form(...), canal: str = Form(...), unidad: str = Form(""),
                    solicitante: str = Form(""), asunto: str = Form(...), descripcion: str = Form(...),
                    c=Depends(conjunto_de), u=Depends(usuario_actual)):
    f = dict(tipo=tipo, canal=canal, unidad=unidad.strip(), solicitante=solicitante.strip()[:120],
             asunto=asunto.strip()[:150], descripcion=descripcion.strip()[:4000])
    if tipo not in TIPOS_PQR or canal not in CANALES_PQR:
        raise HTTPException(400)
    if not f["asunto"] or not f["descripcion"]:
        return await _form_nueva(request, u, c, f, "Escribe el asunto y la descripción.")
    uid = None
    if f["unidad"]:
        r = await row("SELECT id FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], f["unidad"]))
        if not r:
            return await _form_nueva(request, u, c, f, f"La unidad {f['unidad']} no existe en este conjunto.")
        uid = r["id"]
    radicado, nivel, motivo = await crear_pqr(c, uid, tipo, canal, f["solicitante"], f["asunto"], f["descripcion"])
    request.session["aviso"] = f"Registrada como {radicado}." + (
        f" Quedó como urgente: el texto menciona {motivo}." if nivel == 2 else "")
    return RedirectResponse(f"/c/{c['slug']}/pqr/{radicado}", 303)


@app.get("/c/{slug}/pqr/{radicado}")
async def pqr_detalle(request: Request, radicado: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    q = await row("""SELECT q.*, u.codigo FROM pqr q LEFT JOIN unidades u ON u.id = q.unidad_id
                     WHERE q.conjunto_id = %s AND q.radicado = %s""", (c["id"], radicado))
    if not q:
        raise HTTPException(404)
    return await pagina(request, "pqr_detalle.html", u, c, q=q, estados=ESTADOS_PQR,
                        aviso=request.session.pop("aviso", None), ahora=datetime.now(timezone.utc))


@app.post("/c/{slug}/pqr/{radicado}")
async def pqr_actualizar(request: Request, radicado: str, estado: str = Form(...), responsable: str = Form(""),
                         respuesta: str = Form(""), notas: str = Form(""),
                         c=Depends(conjunto_de), u=Depends(usuario_actual)):
    if estado not in ESTADOS_PQR:
        raise HTTPException(400)
    respuesta = respuesta.strip()[:4000]
    destino = RedirectResponse(f"/c/{c['slug']}/pqr/{radicado}", 303)
    if estado == "Resuelta" and not respuesta:
        request.session["aviso"] = "Para marcarla como resuelta, escribe la respuesta que se dio."
        return destino
    r = await row(
        """UPDATE pqr SET estado = %s, responsable = %s, respuesta = %s, notas = %s,
                          cerrada = CASE WHEN %s THEN coalesce(cerrada, now()) ELSE NULL END
           WHERE conjunto_id = %s AND radicado = %s RETURNING id""",
        (estado, responsable.strip()[:120] or None, respuesta or None, notas.strip()[:1000] or None,
         estado == "Resuelta", c["id"], radicado))
    if not r:
        raise HTTPException(404)
    request.session["aviso"] = "Cambios guardados."
    return destino


# --- cartas de cobro ---------------------------------------------------------------
async def _morosos(c, per, codigos=None):
    """Unidades en mora del periodo. Con `codigos`, solo esas: siempre se revalida contra la base."""
    filtro, p = "", [c["id"], per, c["umbral_mora"]]
    if codigos is not None:
        filtro, p = "AND u.codigo = ANY(%s)", [*p, codigos[:300]]
    return await rows(f"""
        SELECT u.codigo, u.id AS unidad_id, p.nombre, p.documento, p.correo, p.whatsapp, c.saldo,
               l.estado AS envio, l.creado AS envio_fecha
        FROM cartera_periodo c JOIN unidades u ON u.id = c.unidad_id
        LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
        LEFT JOIN LATERAL (SELECT estado, creado FROM cartas_log
                           WHERE unidad_id = u.id AND periodo = c.periodo AND canal = 'correo'
                                 AND estado NOT LIKE 'prueba%%'
                           ORDER BY creado DESC LIMIT 1) l ON true
        WHERE c.conjunto_id = %s AND c.periodo = %s AND c.saldo >= %s {filtro}
        ORDER BY c.saldo DESC, u.codigo""", p)


async def _pdfs(c, per, filas):
    ruta = cartas.ruta_plantilla(c["slug"])
    logo = RAIZ / "uploads" / c["slug"] / c["logo"] if c.get("logo") else None

    def trabajo():
        docs = {f["codigo"]: cartas.llenar(ruta, cartas.valores(c, f, per), logo) for f in filas}
        return cartas.a_pdf(docs)
    return await asyncio.to_thread(trabajo)


async def _registrar(c, per, items):
    async with pool.connection() as cx, cx.cursor() as cur:
        await cur.executemany(
            """INSERT INTO cartas_log (conjunto_id, unidad_id, periodo, saldo, canal, estado, detalle)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            [(c["id"], f["unidad_id"], per, f["saldo"], "correo", estado, detalle)
             for f, estado, detalle in items])


def _volver(request, c, per, texto):
    request.session["aviso"] = texto
    q = f"?periodo={per.isoformat()}" if per else ""
    return RedirectResponse(f"/c/{c['slug']}/cartas{q}", 303)


def _whatsapp(c, f, per):
    d = re.sub(r"\D", "", f["whatsapp"] or "")
    d = "57" + d if len(d) == 10 and d[0] == "3" else d
    if len(d) < 11:
        return None
    texto = (f"Cordial saludo, {formato.nombre(f['nombre'])}. La administración del {c['nombre']} le informa "
             f"que su unidad {f['codigo']} registra una cartera pendiente de {formato.cop(f['saldo'])}. "
             "Agradecemos ponerse al día; si ya pagó, envíenos el soporte por favor.")
    return f"https://wa.me/{d}?text={quote(texto)}"


def _nombre_archivo(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:40] or "propietario"


@app.get("/c/{slug}/cartas")
async def cartas_pagina(request: Request, periodo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, periodos = await elegir_periodo(c, periodo)
    filas = await _morosos(c, per) if per else []
    for f in filas:
        f["wa"] = _whatsapp(c, f, per)
    cfg = cartas.leer_correo(c["slug"])
    return await pagina(
        request, "cartas.html", u, c, periodo=per, periodos=periodos, filas=filas,
        aviso=request.session.pop("aviso", None), correo=cfg and cfg["usuario"],
        plantilla_propia=(RAIZ / "plantillas" / c["slug"] / "carta_moroso.docx").exists(),
        marcadores=cartas.MARCADORES)


@app.get("/c/{slug}/cartas/listado.docx")
async def cartas_listado(periodo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    if per is None:
        raise HTTPException(404)
    datos = await asyncio.to_thread(cartas.listado_docx, c["nombre"], per, await _morosos(c, per))
    return Response(datos, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="morosos_{c["slug"]}_{per:%Y-%m}.docx"'})


@app.get("/c/{slug}/cartas/plantilla.docx")
async def plantilla_descargar(c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return Response(cartas.ruta_plantilla(c["slug"]).read_bytes(),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": 'attachment; filename="carta_moroso.docx"'})


@app.get("/c/{slug}/cartas/{codigo}.pdf")
async def carta_pdf(codigo: str, periodo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    filas = await _morosos(c, per, [codigo]) if per else []
    if not filas:
        raise HTTPException(404, "Esa unidad no está en mora en este periodo.")
    try:
        pdf = (await _pdfs(c, per, filas))[codigo]
    except cartas.ErrorCarta as e:
        raise HTTPException(500, str(e)) from e
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="carta_{codigo}.pdf"'})


@app.post("/c/{slug}/cartas/zip")
async def cartas_zip(request: Request, periodo: str = Form(""), sel: list[str] = Form(default=[]),
                     c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    filas = await _morosos(c, per, sel) if per and sel else []
    if not filas:
        return _volver(request, c, per, "Selecciona al menos una unidad en mora.")
    try:
        pdfs = await _pdfs(c, per, filas)
    except cartas.ErrorCarta as e:
        return _volver(request, c, per, str(e))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in filas:
            z.writestr(f"{f['codigo']}_{_nombre_archivo(f['nombre'])}.pdf", pdfs[f["codigo"]])
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="cartas_{c["slug"]}_{per:%Y-%m}.zip"'})


@app.post("/c/{slug}/cartas/enviar")
async def cartas_enviar(request: Request, periodo: str = Form(""), sel: list[str] = Form(default=[]),
                        c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    cfg = cartas.leer_correo(c["slug"])
    if not cfg:
        return _volver(request, c, per, "Antes de enviar, configura la cuenta de correo del conjunto.")
    prueba = c["correo_pruebas"]  # modo prueba: NADA sale a los propietarios
    filas = await _morosos(c, per, sel) if per and sel else []
    con = [f for f in filas if f["correo"] or prueba]
    if not con:
        return _volver(request, c, per, "Ninguna de las unidades seleccionadas está en mora y tiene correo registrado.")
    try:
        pdfs = await _pdfs(c, per, con)
        msgs = [cartas.mensaje(cfg, c, prueba or f["correo"], f["codigo"], per, pdfs[f["codigo"]],
                               prueba_de=(f["correo"] or "") if prueba else None) for f in con]
        res = await asyncio.to_thread(cartas.enviar_lote, cfg, msgs)
    except cartas.ErrorCarta as e:
        return _volver(request, c, per, str(e))
    await _registrar(c, per, [
        (f, ("prueba" if prueba else "enviada") if r is None else ("prueba_error" if prueba else "error"), r)
        for f, r in zip(con, res)])
    ok, sin = res.count(None), len(filas) - len(con)
    if prueba:
        texto = f"Modo prueba: {ok} de {len(con)} cartas llegaron a {prueba}. Ninguna salió a los propietarios."
    else:
        texto = f"Se enviaron {ok} de {len(con)} cartas."
        if len(con) - ok:
            texto += f" {len(con) - ok} fallaron: aparecen marcadas en la lista."
        if sin:
            texto += f" {sin} no tienen correo registrado."
    return _volver(request, c, per, texto)


@app.post("/c/{slug}/cartas/prueba")
async def cartas_prueba(request: Request, periodo: str = Form(""), sel: list[str] = Form(default=[]),
                        c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, periodo)
    cfg = cartas.leer_correo(c["slug"])
    if not cfg:
        return _volver(request, c, per, "Antes de enviar, configura la cuenta de correo del conjunto.")
    filas = await _morosos(c, per, sel[:1]) if per and sel else []
    if not filas:
        return _volver(request, c, per, "Selecciona una unidad en mora para la prueba.")
    try:
        pdf = (await _pdfs(c, per, filas))[filas[0]["codigo"]]
        destino = c["correo_pruebas"] or u["email"]
        m = cartas.mensaje(cfg, c, destino, filas[0]["codigo"], per, pdf, prueba_de=filas[0]["correo"] or "")
        res = await asyncio.to_thread(cartas.enviar_lote, cfg, [m])
    except cartas.ErrorCarta as e:
        return _volver(request, c, per, str(e))
    await _registrar(c, per, [(filas[0], "prueba", res[0])])
    return _volver(request, c, per, f"Prueba enviada a {destino}." if res[0] is None
                   else f"No se pudo enviar la prueba: {res[0]}")


@app.post("/c/{slug}/cartas/plantilla")
async def plantilla_subir(request: Request, archivo: UploadFile = File(...),
                          c=Depends(conjunto_de), u=Depends(usuario_actual)):
    datos = await archivo.read(2_000_001)
    try:
        cartas.validar_plantilla(datos)
    except cartas.ErrorCarta as e:
        return _volver(request, c, None, str(e))
    destino = RAIZ / "plantillas" / c["slug"]
    destino.mkdir(parents=True, exist_ok=True)
    (destino / "carta_moroso.docx").write_bytes(datos)
    return _volver(request, c, None, "Plantilla actualizada. Las próximas cartas la usarán.")


@app.post("/c/{slug}/correo")
async def correo_guardar(request: Request, usuario: str = Form(...), clave: str = Form(...),
                         c=Depends(conjunto_de), u=Depends(usuario_actual)):
    try:
        await asyncio.to_thread(cartas.guardar_correo, c["slug"], usuario, clave)
    except cartas.ErrorCarta as e:
        return _volver(request, c, None, str(e))
    return _volver(request, c, None, f"Cuenta {usuario.strip()} conectada y guardada.")
