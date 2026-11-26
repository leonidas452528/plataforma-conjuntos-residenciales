"""Portal del residente y, del lado de la administración, la gestión de códigos y comprobantes.

Residente:  /r/{slug}/...   ingreso con apto + código; ve solo SU unidad.
Admin:      /c/{slug}/portal, /c/{slug}/comprobantes, /c/{slug}/archivo/...
"""
import asyncio
import re
import secrets
from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

import auth
from comun import (RAIZ, TIPOS_PQR, bloqueado, comunicados_visibles, conjunto_de, crear_pqr, elegir_periodo,
                   fallo, pagina, plantillas, usuario_actual)
from db import pool, row, rows

router = APIRouter()

ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O/1/I para que se pueda dictar por teléfono
MAX_ARCHIVO = 5 * 1024 * 1024
UPLOADS = RAIZ / "uploads"
FIRMAS = {b"\xff\xd8\xff": ("image/jpeg", ".jpg"), b"\x89PNG\r\n\x1a\n": ("image/png", ".png"),
          b"%PDF-": ("application/pdf", ".pdf")}
TIPOS_RESIDENTE = [t for t in TIPOS_PQR if t != "Felicitación"] + ["Felicitación"]


class ErrorPortal(Exception):
    """Mensaje pensado para mostrarse tal cual a quien usa la pantalla."""


# --- archivos -----------------------------------------------------------------------
async def _guardar(slug: str, archivo: UploadFile | None, obligatorio: bool):
    """Valida por contenido (no por nombre ni por el tipo que declara el navegador) y guarda
    con un nombre aleatorio. Devuelve (nombre, mime) o (None, None)."""
    datos = await archivo.read(MAX_ARCHIVO + 1) if archivo is not None else b""
    if not datos:
        if obligatorio:
            raise ErrorPortal("Adjunta la foto o el PDF del comprobante.")
        return None, None
    if len(datos) > MAX_ARCHIVO:
        raise ErrorPortal("El archivo pesa más de 5 MB. Toma la foto con menos resolución o envía el PDF.")
    for firma, (mime, ext) in FIRMAS.items():
        if datos.startswith(firma):
            carpeta = UPLOADS / slug
            carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
            nombre = secrets.token_hex(16) + ext
            (carpeta / nombre).write_bytes(datos)
            return nombre, mime
    raise ErrorPortal("Solo se aceptan fotos JPG o PNG, o archivos PDF.")


def _servir(slug: str, nombre: str, mime: str) -> Response:
    ruta = UPLOADS / slug / nombre
    if not ruta.is_file() or ruta.parent != UPLOADS / slug:
        raise HTTPException(404)
    # los PDF se descargan (no se ejecutan en nuestro origen); las imágenes se muestran
    disp = "inline" if mime.startswith("image/") else f'attachment; filename="{nombre}"'
    return Response(ruta.read_bytes(), media_type=mime, headers={
        "X-Content-Type-Options": "nosniff", "Content-Disposition": disp, "Cache-Control": "private, no-store"})


def _sin_cache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


# =============================== RESIDENTE ===========================================
async def _conjunto_publico(slug: str):
    c = await row("SELECT id, slug, nombre, logo, portal_saldo, umbral_mora FROM conjuntos WHERE slug = %s", (slug,))
    if not c:
        raise HTTPException(404)
    return c


async def residente(slug: str, request: Request):
    rid = request.session.get("rid")
    r = rid and await row(
        """SELECT u.id AS unidad_id, u.codigo, u.torre, c.id AS cid, c.slug, c.nombre, c.logo, c.portal_saldo, c.umbral_mora,
                  a.creado AS emitido, p.nombre AS propietario
           FROM unidades u JOIN conjuntos c ON c.id = u.conjunto_id
           JOIN portal_acceso a ON a.unidad_id = u.id
           LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
           WHERE u.id = %s AND c.slug = %s""", (rid, slug))
    # si la administración reemite el código, las sesiones anteriores dejan de valer
    if not r or request.session.get("rv") != r["emitido"].isoformat():
        raise HTTPException(303, headers={"Location": f"/r/{slug}"})
    return r


def _pag(request, nombre, r=None, c=None, status_code=200, **ctx):
    return plantillas.TemplateResponse(request, nombre, {"r": r, "c": c or r, **ctx}, status_code=status_code)


@router.get("/r/{slug}")
async def r_login(request: Request, slug: str):
    return _pag(request, "portal_login.html", c=await _conjunto_publico(slug), error=None, apto="")


@router.post("/r/{slug}/ingresar")
async def r_ingresar(request: Request, slug: str, apto: str = Form(...), codigo: str = Form(...)):
    c = await _conjunto_publico(slug)
    apto = apto.strip()[:12]
    codigo = re.sub(r"[\s-]", "", codigo).upper()[:16]
    claves = [f"r|{request.client.host}|{slug}", f"r|{slug}|{apto}"]  # por origen y por unidad
    if any(bloqueado(k) for k in claves):
        return _pag(request, "portal_login.html", c=c, apto=apto, status_code=429,
                    error="Demasiados intentos. Espera cinco minutos y vuelve a probar.")
    a = await row(
        """SELECT a.unidad_id, a.codigo_hash, a.creado FROM portal_acceso a JOIN unidades u ON u.id = a.unidad_id
           WHERE a.conjunto_id = %s AND u.codigo = %s""", (c["id"], apto))
    # se verifica siempre, aunque no exista, para que el tiempo de respuesta no delate qué aptos tienen acceso
    ok = await asyncio.to_thread(auth.verificar, codigo, a["codigo_hash"] if a else auth.hashear("x"))
    if not (a and ok):
        for k in claves:
            fallo(k)
        return _pag(request, "portal_login.html", c=c, apto=apto, status_code=401,
                    error="El apartamento o el código no coinciden. Revisa el código que te entregó la administración.")
    request.session.clear()
    request.session["rid"], request.session["rv"] = a["unidad_id"], a["creado"].isoformat()
    await row("UPDATE portal_acceso SET ultimo_ingreso = now() WHERE unidad_id = %s RETURNING 1", (a["unidad_id"],))
    # primer ingreso: si ya hay política publicada y la unidad no tiene registro vigente, se piden los datos
    f = await row("""SELECT coalesce(c.politica_texto, '') <> '' AS politica,
                          EXISTS (SELECT 1 FROM registros r WHERE r.unidad_id = %s AND r.tipo = 'propietario'
                                  AND r.vigente) AS registrado
                   FROM conjuntos c WHERE c.id = %s""", (a["unidad_id"], c["id"]))
    if f["politica"] and not f["registrado"]:
        request.session["aviso"] = "Bienvenido. Para continuar, completa los datos del propietario (una sola vez)."
        return RedirectResponse(f"/r/{slug}/registro/propietario", 303)
    return RedirectResponse(f"/r/{slug}/inicio", 303)


@router.post("/r/{slug}/salir")
async def r_salir(request: Request, slug: str):
    request.session.clear()
    return RedirectResponse(f"/r/{slug}", 303)


@router.get("/r/{slug}/inicio")
async def r_inicio(request: Request, r=Depends(residente)):
    estado = None
    if r["portal_saldo"]:
        estado = await row("SELECT * FROM cartera_periodo WHERE unidad_id = %s ORDER BY periodo DESC LIMIT 1",
                           (r["unidad_id"],))
    mensajes, comprobantes, comunicados = await asyncio.gather(
        rows("""SELECT radicado, tipo, asunto, estado, creado, respuesta IS NOT NULL AS respondida
                FROM pqr WHERE unidad_id = %s ORDER BY creado DESC LIMIT 20""", (r["unidad_id"],)),
        rows("""SELECT id, valor, fecha_pago, estado, nota, creado FROM comprobantes
                WHERE unidad_id = %s ORDER BY creado DESC LIMIT 10""", (r["unidad_id"],)),
        comunicados_visibles(r["unidad_id"], 8))
    atraso = None
    if estado:
        hoy = date.today()
        atraso = (hoy.year - estado["periodo"].year) * 12 + hoy.month - estado["periodo"].month
    return _pag(request, "portal_inicio.html", r, estado=estado, atraso=atraso, mensajes=mensajes,
                comprobantes=comprobantes, comunicados=comunicados, aviso=request.session.pop("aviso", None))


@router.get("/r/{slug}/mensaje")
async def r_mensaje(request: Request, r=Depends(residente)):
    return _pag(request, "portal_mensaje.html", r, tipos=TIPOS_RESIDENTE, f={"tipo": "Petición"}, error=None)


@router.post("/r/{slug}/mensaje")
async def r_mensaje_enviar(request: Request, tipo: str = Form(...), asunto: str = Form(...),
                           descripcion: str = Form(...), foto: UploadFile | None = File(None),
                           r=Depends(residente)):
    f = dict(tipo=tipo, asunto=asunto.strip()[:150], descripcion=descripcion.strip()[:4000])

    def error(msg):
        return _pag(request, "portal_mensaje.html", r, tipos=TIPOS_RESIDENTE, f=f, error=msg)
    if tipo not in TIPOS_PQR:
        raise HTTPException(400)
    if not f["asunto"] or not f["descripcion"]:
        return error("Escribe el asunto y cuéntanos qué pasó o qué necesitas.")
    hoy = await row("SELECT count(*) AS n FROM pqr WHERE unidad_id = %s AND canal = 'Portal' "
                    "AND creado > now() - interval '24 hours'", (r["unidad_id"],))
    if hoy["n"] >= 10:
        return error("Ya enviaste varios mensajes hoy. La administración los está revisando.")
    try:
        adj, mime = await _guardar(r["slug"], foto, obligatorio=False)
    except ErrorPortal as e:
        return error(str(e))
    radicado, nivel, _ = await crear_pqr(
        {"id": r["cid"]}, r["unidad_id"], tipo, "Portal", r["propietario"] or f"Residente apto {r['codigo']}",
        f["asunto"], f["descripcion"], adj, mime)
    request.session["aviso"] = f"Recibimos tu mensaje. Tu número de radicado es {radicado}."
    if nivel == 2:
        request.session["aviso"] += " Si es una emergencia, llama también a la portería o a la línea 123."
    return RedirectResponse(f"/r/{r['slug']}/mensaje/{radicado}", 303)


@router.get("/r/{slug}/mensaje/{radicado}")
async def r_mensaje_ver(request: Request, radicado: str, r=Depends(residente)):
    q = await row("""SELECT radicado, tipo, asunto, descripcion, estado, respuesta, creado, fecha_limite, adjunto
                     FROM pqr WHERE unidad_id = %s AND radicado = %s""", (r["unidad_id"], radicado))
    if not q:
        raise HTTPException(404)
    return _pag(request, "portal_mensaje_ver.html", r, q=q, aviso=request.session.pop("aviso", None))


@router.get("/r/{slug}/comprobante")
async def r_comprobante(request: Request, r=Depends(residente)):
    return _pag(request, "portal_comprobante.html", r, f={}, error=None, hoy=date.today())


@router.post("/r/{slug}/comprobante")
async def r_comprobante_enviar(request: Request, valor: str = Form(...), fecha_pago: str = Form(...),
                               referencia: str = Form(""), archivo: UploadFile = File(...),
                               r=Depends(residente)):
    f = dict(valor=valor, fecha_pago=fecha_pago, referencia=referencia.strip()[:60])

    def error(msg):
        return _pag(request, "portal_comprobante.html", r, f=f, error=msg, hoy=date.today())
    monto = int(re.sub(r"\D", "", valor) or 0)
    try:
        fecha = date.fromisoformat(fecha_pago)
    except ValueError:
        return error("Escribe la fecha en que hiciste el pago.")
    if monto <= 0 or monto > 100_000_000:
        return error("Escribe el valor pagado, solo números.")
    if fecha > date.today() or fecha < date.today() - timedelta(days=366):
        return error("La fecha del pago no es válida.")
    pend = await row("SELECT count(*) AS n FROM comprobantes WHERE unidad_id = %s AND estado = 'Pendiente'",
                     (r["unidad_id"],))
    if pend["n"] >= 10:
        return error("Tienes varios comprobantes por revisar. Espera a que la administración los verifique.")
    try:
        nombre, mime = await _guardar(r["slug"], archivo, obligatorio=True)
    except ErrorPortal as e:
        return error(str(e))
    await row("""INSERT INTO comprobantes (conjunto_id, unidad_id, valor, fecha_pago, referencia, archivo, tipo_mime)
                 VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
              (r["cid"], r["unidad_id"], monto, fecha, f["referencia"] or None, nombre, mime))
    request.session["aviso"] = "Recibimos tu comprobante. La administración lo verificará y verás aquí su estado."
    return RedirectResponse(f"/r/{r['slug']}/inicio", 303)


@router.get("/r/{slug}/archivo/{clase}/{ident}")
async def r_archivo(clase: str, ident: str, r=Depends(residente)):
    if clase == "mensaje":
        a = await row("SELECT adjunto AS n, adjunto_mime AS m FROM pqr WHERE unidad_id = %s AND radicado = %s",
                      (r["unidad_id"], ident))
    elif clase == "comprobante" and ident.isdigit():
        a = await row("SELECT archivo AS n, tipo_mime AS m FROM comprobantes WHERE unidad_id = %s AND id = %s",
                      (r["unidad_id"], int(ident)))
    else:
        a = None
    if not a or not a["n"]:
        raise HTTPException(404)
    return _servir(r["slug"], a["n"], a["m"])


# ============================== ADMINISTRACIÓN =======================================
@router.get("/c/{slug}/portal")
async def a_portal(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    per, _ = await elegir_periodo(c, "")
    est, pend = await asyncio.gather(
        row("""SELECT (SELECT count(*) FROM unidades WHERE conjunto_id = %s) AS unidades,
                      count(*) AS con_codigo,
                      count(*) FILTER (WHERE ultimo_ingreso > now() - interval '30 days') AS activos
               FROM portal_acceso WHERE conjunto_id = %s""", (c["id"], c["id"])),
        row("SELECT count(*) AS n FROM comprobantes WHERE conjunto_id = %s AND estado = 'Pendiente'", (c["id"],)))
    atraso = None
    if per:
        hoy = date.today()
        atraso = (hoy.year - per.year) * 12 + hoy.month - per.month
    return await pagina(request, "portal_admin.html", u, c, est=est, pendientes=pend["n"], periodo=per,
                        aviso=request.session.pop("aviso", None), url=f"/r/{c['slug']}")


@router.post("/c/{slug}/portal/codigos")
async def a_codigos(request: Request, unidad: str = Form(""), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    """Genera códigos para las unidades sin acceso, o reemite el de una sola unidad.
    Los códigos se muestran UNA vez: en la base solo queda el hash."""
    unidad = unidad.strip()
    if unidad:
        objetivo = await rows("SELECT id, codigo, torre FROM unidades WHERE conjunto_id = %s AND codigo = %s",
                              (c["id"], unidad))
        if not objetivo:
            request.session["aviso"] = f"La unidad {unidad} no existe en este conjunto."
            return RedirectResponse(f"/c/{c['slug']}/portal", 303)
    else:
        objetivo = await rows(
            """SELECT u.id, u.codigo, u.torre FROM unidades u
               WHERE u.conjunto_id = %s AND NOT EXISTS (SELECT 1 FROM portal_acceso a WHERE a.unidad_id = u.id)
               ORDER BY u.torre, u.codigo""", (c["id"],))
    if not objetivo:
        request.session["aviso"] = "Todas las unidades ya tienen código de acceso."
        return RedirectResponse(f"/c/{c['slug']}/portal", 303)

    def generar():
        out = []
        for x in objetivo:
            codigo = "".join(secrets.choice(ALFABETO) for _ in range(8))
            out.append((x["id"], x["codigo"], x["torre"], codigo, auth.hashear(codigo)))
        return out
    lote = await asyncio.to_thread(generar)  # scrypt por unidad: se hace fuera del hilo principal
    async with pool.connection() as cx, cx.cursor() as cur:
        await cur.executemany(
            """INSERT INTO portal_acceso (unidad_id, conjunto_id, codigo_hash) VALUES (%s, %s, %s)
               ON CONFLICT (unidad_id) DO UPDATE SET codigo_hash = EXCLUDED.codigo_hash,
                    creado = now(), ultimo_ingreso = NULL""",
            [(uid, c["id"], h) for uid, _, _, _, h in lote])
    nombres = {r["unidad_id"]: r["nombre"] for r in await rows(
        "SELECT unidad_id, nombre FROM personas WHERE conjunto_id = %s AND rol = 'propietario' AND principal",
        (c["id"],))}
    tarjetas = [{"apto": a, "torre": t, "codigo": f"{k[:4]}-{k[4:]}", "nombre": nombres.get(i, "")}
                for i, a, t, k, _ in lote]
    return _sin_cache(await pagina(request, "portal_codigos.html", u, c, tarjetas=tarjetas,
                                   url=f"/r/{c['slug']}"))


@router.post("/c/{slug}/portal/saldo")
async def a_saldo(request: Request, visible: str = Form(...), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    activo = visible == "si"
    await row("UPDATE conjuntos SET portal_saldo = %s WHERE id = %s RETURNING id", (activo, c["id"]))
    request.session["aviso"] = ("Los residentes ya ven su estado de cuenta en el portal." if activo
                                else "Los residentes dejaron de ver su estado de cuenta.")
    return RedirectResponse(f"/c/{c['slug']}/portal", 303)


@router.get("/c/{slug}/comprobantes")
async def a_comprobantes(request: Request, estado: str = "Pendiente", c=Depends(conjunto_de),
                         u=Depends(usuario_actual)):
    estado = estado if estado in ("Pendiente", "Verificado", "Rechazado") else "Pendiente"
    lista, cuentas = await asyncio.gather(
        rows("""SELECT k.id, k.valor, k.fecha_pago, k.referencia, k.estado, k.creado, un.codigo,
                       p.nombre AS propietario
                FROM comprobantes k JOIN unidades un ON un.id = k.unidad_id
                LEFT JOIN personas p ON p.unidad_id = un.id AND p.rol = 'propietario' AND p.principal
                WHERE k.conjunto_id = %s AND k.estado = %s ORDER BY k.creado DESC LIMIT 100""",
             (c["id"], estado)),
        rows("SELECT estado, count(*) AS n FROM comprobantes WHERE conjunto_id = %s GROUP BY estado",
             (c["id"],)))
    return await pagina(request, "comprobantes.html", u, c, lista=lista, estado=estado,
                        cuentas={r["estado"]: r["n"] for r in cuentas}, aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/comprobantes/{ident}")
async def a_comprobante(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await row("""SELECT k.*, un.codigo, p.nombre AS propietario
                     FROM comprobantes k JOIN unidades un ON un.id = k.unidad_id
                     LEFT JOIN personas p ON p.unidad_id = un.id AND p.rol = 'propietario' AND p.principal
                     WHERE k.conjunto_id = %s AND k.id = %s""", (c["id"], ident))
    if not k:
        raise HTTPException(404)
    return await pagina(request, "comprobante.html", u, c, k=k, aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/comprobantes/{ident}")
async def a_comprobante_revisar(request: Request, ident: int, estado: str = Form(...), nota: str = Form(""),
                                c=Depends(conjunto_de), u=Depends(usuario_actual)):
    nota = nota.strip()[:500]
    destino = RedirectResponse(f"/c/{c['slug']}/comprobantes/{ident}", 303)
    if estado not in ("Verificado", "Rechazado"):
        raise HTTPException(400)
    if estado == "Rechazado" and not nota:
        request.session["aviso"] = "Para rechazarlo, escribe el motivo: el residente lo verá."
        return destino
    async with pool.connection() as cx:  # una sola transacción: o queda revisado y pagado, o nada
        cur = await cx.execute(
            """UPDATE comprobantes SET estado = %s, nota = %s, revisado = now()
               WHERE conjunto_id = %s AND id = %s AND estado <> 'Verificado'
               RETURNING unidad_id, valor, fecha_pago, referencia""",
            (estado, nota or None, c["id"], ident))
        k = await cur.fetchone()
        if k and estado == "Verificado":
            await cx.execute(
                """INSERT INTO pagos (conjunto_id, unidad_id, periodo, valor, factura, fuente)
                   VALUES (%s, %s, date_trunc('month', %s::date)::date, %s, %s, 'portal')""",
                (c["id"], k["unidad_id"], k["fecha_pago"], k["valor"], k["referencia"]))
    request.session["aviso"] = ("Comprobante verificado y registrado como pago." if k and estado == "Verificado"
                                else "Comprobante rechazado; el residente verá el motivo." if k
                                else "Ese comprobante ya estaba verificado y no se puede modificar.")
    return destino


@router.get("/c/{slug}/archivo/{clase}/{ident}")
async def a_archivo(clase: str, ident: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    if clase == "mensaje":
        a = await row("SELECT adjunto AS n, adjunto_mime AS m FROM pqr WHERE conjunto_id = %s AND radicado = %s",
                      (c["id"], ident))
    elif clase == "comprobante" and ident.isdigit():
        a = await row("SELECT archivo AS n, tipo_mime AS m FROM comprobantes WHERE conjunto_id = %s AND id = %s",
                      (c["id"], int(ident)))
    else:
        a = None
    if not a or not a["n"]:
        raise HTTPException(404)
    return _servir(c["slug"], a["n"], a["m"])


# ------------------------------- logo del conjunto -------------------------------------
@router.get("/logo/{slug}")
async def logo_publico(slug: str):
    """Público a propósito: el logo aparece en la pantalla de ingreso del portal."""
    c = await row("SELECT slug, logo, logo_mime FROM conjuntos WHERE slug = %s", (slug,))
    if not c or not c["logo"]:
        raise HTTPException(404)
    resp = _servir(c["slug"], c["logo"], c["logo_mime"])
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@router.post("/c/{slug}/portal/logo")
async def a_logo(request: Request, archivo: UploadFile = File(...), c=Depends(conjunto_de),
                 u=Depends(usuario_actual)):
    datos = await archivo.read(1_000_001)
    destino = RedirectResponse(f"/c/{c['slug']}/portal", 303)
    ext, mime = next(((e, m) for f, (m, e) in FIRMAS.items() if m.startswith("image/") and datos.startswith(f)),
                     (None, None))
    if len(datos) > 1_000_000 or not ext:
        request.session["aviso"] = "El logo debe ser una imagen PNG o JPG de hasta 1 MB."
        return destino
    carpeta = UPLOADS / c["slug"]
    carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
    nombre = f"logo-{secrets.token_hex(6)}{ext}"  # nombre nuevo cada vez: así el navegador no muestra el anterior
    (carpeta / nombre).write_bytes(datos)
    if c["logo"]:
        (carpeta / c["logo"]).unlink(missing_ok=True)
    await row("UPDATE conjuntos SET logo = %s, logo_mime = %s WHERE id = %s RETURNING id", (nombre, mime, c["id"]))
    request.session["aviso"] = "Logo actualizado. Ya aparece en el menú, en el portal y en las cartas."
    return destino
