"""Claves del portal pedidas por el propio residente.

  · El residente escribe su apartamento y elige correo o WhatsApp (/r/{slug}/solicitar-clave).
  · Primera vez + correo registrado: el código se emite solo y se envía a ESE correo (nunca se muestra en pantalla).
  · Todo lo demás (WhatsApp, reemisión, sin correo) queda en una cola que atiende la administración, que ve un
    botón «Emitir y enviar» o «Emitir y abrir WhatsApp». No hay API gratuita de WhatsApp: el mensaje queda listo
    y un clic lo envía desde el WhatsApp de la administración.
  · La respuesta al residente es siempre la misma: no revela qué apartamentos existen ni qué contactos hay.
  · En modo prueba (conjuntos.correo_pruebas) los correos salen a la dirección de pruebas, como el resto.
"""
import asyncio
import re
import secrets
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

import auth
import cartas
from comun import bloqueado, conjunto_de, fallo, pagina, usuario_actual
from db import pool, row, rows
from portal import ALFABETO, _pag, _conjunto_publico

router = APIRouter()
GENERICO = ("Si el apartamento tiene un contacto registrado, recibirás el código en unos minutos. "
            "Si no te llega, pídelo en la administración.")


def whatsapp_url(numero: str, texto: str) -> str | None:
    """wa.me con el mensaje ya escrito. Celular colombiano de 10 dígitos → antepone 57."""
    d = re.sub(r"\D", "", numero or "")
    if len(d) == 10 and d.startswith("3"):
        d = "57" + d
    if not 11 <= len(d) <= 15:
        return None
    return f"https://wa.me/{d}?text={quote(texto)}"


async def _contacto(conjunto_id: int, unidad_id: int) -> dict:
    return await row(
        """SELECT p.nombre,
                  coalesce(nullif(p.correo, ''), r.correo) AS correo,
                  coalesce(nullif(p.whatsapp, ''), nullif(p.telefono, '')) AS celular
           FROM unidades u
           LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
           LEFT JOIN registros r ON r.unidad_id = u.id AND r.tipo = 'propietario' AND r.vigente
           WHERE u.id = %s AND u.conjunto_id = %s""", (unidad_id, conjunto_id)) or {}


async def emitir_codigo(conjunto_id: int, unidad_id: int) -> str:
    """Código nuevo (cierra sesiones anteriores). En la base solo queda el hash."""
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(8))
    h = await asyncio.to_thread(auth.hashear, codigo)
    await row("""INSERT INTO portal_acceso (unidad_id, conjunto_id, codigo_hash) VALUES (%s, %s, %s)
                 ON CONFLICT (unidad_id) DO UPDATE SET codigo_hash = EXCLUDED.codigo_hash, creado = now(),
                      ultimo_ingreso = NULL RETURNING 1""", (unidad_id, conjunto_id, h))
    return codigo


def _mensaje(c, apto: str, codigo: str, url: str) -> str:
    return (f"{c['nombre']}: tu código para el portal del residente es {codigo[:4]}-{codigo[4:]}. "
            f"Ingresa con el apartamento {apto} en {url}. Si no lo solicitaste, ignora este mensaje.")


async def _enviar_correo(c, correo: str, apto: str, codigo: str, url: str) -> bool:
    cfg = cartas.leer_correo(c["slug"])
    prueba = c.get("correo_pruebas")
    destino = prueba or correo
    if not cfg or not destino:
        return False
    m = EmailMessage()
    m["From"] = formataddr((c["nombre"], cfg["usuario"]))
    m["To"] = destino
    if c.get("correo_admin"):
        m["Reply-To"] = c["correo_admin"]
    m["Subject"] = ("[PRUEBA] " if prueba else "") + f"Tu código de acceso — {c['nombre']}"
    aviso = f"*** CORREO DE PRUEBA *** En producción iría a: {correo}.\n\n" if prueba else ""
    m.set_content(f"{aviso}Cordial saludo,\n\n{_mensaje(c, apto, codigo, url)}\n\nAtentamente,\nAdministración — {c['nombre']}\n")
    try:
        return (await asyncio.to_thread(cartas.enviar_lote, cfg, [m]))[0] is None
    except cartas.ErrorCarta:
        return False


# --- residente ---------------------------------------------------------------------------
@router.post("/r/{slug}/solicitar-clave")
async def r_solicitar(request: Request, slug: str, apto: str = Form(...), canal: str = Form("correo")):
    c = await _conjunto_publico(slug)
    apto, canal = apto.strip()[:12], canal if canal in ("correo", "whatsapp") else "correo"
    claves = [f"s|{request.client.host}|{slug}", f"s|{slug}|{apto}"]
    if any(bloqueado(k) for k in claves):
        return _pag(request, "portal_login.html", c=c, apto=apto, status_code=429,
                    error="Demasiadas solicitudes. Espera cinco minutos y vuelve a probar.")
    for k in claves:
        fallo(k)  # cada solicitud cuenta: máximo 5 cada 5 minutos por origen y por unidad
    u = await row("SELECT id, codigo FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], apto))
    if u:
        cc = await row("SELECT * FROM conjuntos WHERE id = %s", (c["id"],))
        ya = await row("SELECT 1 AS x FROM portal_acceso WHERE unidad_id = %s", (u["id"],))
        con = await _contacto(c["id"], u["id"])
        enviado = False
        if canal == "correo" and not ya and con.get("correo"):  # primera vez: se emite y se envía sola
            codigo = await emitir_codigo(c["id"], u["id"])
            enviado = await _enviar_correo(cc, con["correo"], u["codigo"], codigo, str(request.base_url) + f"r/{slug}")
        if not enviado:
            motivo = ("ya tenía código" if ya else "sin correo registrado" if canal == "correo" and not con.get("correo")
                      else "pidió WhatsApp" if canal == "whatsapp" else "el correo no pudo enviarse")
            if not await row("SELECT 1 AS x FROM solicitudes_clave WHERE unidad_id = %s AND estado = 'Pendiente'", (u["id"],)):
                await row("""INSERT INTO solicitudes_clave (conjunto_id, unidad_id, canal, motivo)
                             VALUES (%s, %s, %s, %s) RETURNING id""", (c["id"], u["id"], canal, motivo))
    return _pag(request, "portal_login.html", c=c, apto=apto, error=None, info=GENERICO)


# --- administración ----------------------------------------------------------------------
@router.get("/c/{slug}/portal/solicitudes")
async def a_solicitudes(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    lista = await rows(
        """SELECT s.id, s.canal, s.motivo, s.creado, s.estado, un.codigo,
                  p.nombre, coalesce(nullif(p.correo, ''), r.correo) AS correo,
                  coalesce(nullif(p.whatsapp, ''), nullif(p.telefono, '')) AS celular
           FROM solicitudes_clave s JOIN unidades un ON un.id = s.unidad_id
           LEFT JOIN personas p ON p.unidad_id = un.id AND p.rol = 'propietario' AND p.principal
           LEFT JOIN registros r ON r.unidad_id = un.id AND r.tipo = 'propietario' AND r.vigente
           WHERE s.conjunto_id = %s ORDER BY (s.estado = 'Pendiente') DESC, s.creado DESC LIMIT 60""", (c["id"],))
    return await pagina(request, "portal_solicitudes.html", u, c, lista=lista,
                        aviso=request.session.pop("aviso", None), prueba=c.get("correo_pruebas"))


@router.post("/c/{slug}/portal/solicitudes/{ident}")
async def a_atender(request: Request, ident: int, accion: str = Form(...), c=Depends(conjunto_de),
                    u=Depends(usuario_actual)):
    s = await row("""SELECT s.id, s.unidad_id, s.estado, un.codigo FROM solicitudes_clave s
                     JOIN unidades un ON un.id = s.unidad_id WHERE s.id = %s AND s.conjunto_id = %s""", (ident, c["id"]))
    if not s or s["estado"] != "Pendiente":
        raise HTTPException(404)
    volver = RedirectResponse(f"/c/{c['slug']}/portal/solicitudes", 303)
    if accion == "descartar":
        await row("UPDATE solicitudes_clave SET estado = 'Descartada', atendida = now() WHERE id = %s RETURNING id", (ident,))
        return volver
    if accion not in ("correo", "whatsapp"):
        raise HTTPException(400)
    con = await _contacto(c["id"], s["unidad_id"])
    url = str(request.base_url) + f"r/{c['slug']}"
    if accion == "correo":
        if not con.get("correo"):
            request.session["aviso"] = f"El apartamento {s['codigo']} no tiene correo registrado."
            return volver
        codigo = await emitir_codigo(c["id"], s["unidad_id"])
        ok = await _enviar_correo(c, con["correo"], s["codigo"], codigo, url)
        if not ok:
            request.session["aviso"] = "No se pudo enviar el correo (¿Gmail sin conectar?). El código anterior quedó anulado; emite otro."
            return volver
        await row("UPDATE solicitudes_clave SET estado = 'Atendida', atendida = now() WHERE id = %s RETURNING id", (ident,))
        request.session["aviso"] = (f"Código enviado al correo de pruebas ({c['correo_pruebas']}); modo prueba activo."
                                    if c.get("correo_pruebas") else f"Código enviado al correo del apartamento {s['codigo']}.")
        return volver
    # whatsapp: se emite ahora y se muestra una sola vez con el botón que abre el chat con el mensaje escrito
    enlace = whatsapp_url(con.get("celular") or "", "")
    if not enlace:
        request.session["aviso"] = f"El apartamento {s['codigo']} no tiene un celular válido registrado."
        return volver
    codigo = await emitir_codigo(c["id"], s["unidad_id"])
    await row("UPDATE solicitudes_clave SET estado = 'Atendida', atendida = now() WHERE id = %s RETURNING id", (ident,))
    wa = whatsapp_url(con["celular"], _mensaje(c, s["codigo"], codigo, url))
    resp = await pagina(request, "portal_whatsapp.html", u, c, apto=s["codigo"], nombre=con.get("nombre"), wa=wa,
                        codigo=f"{codigo[:4]}-{codigo[4:]}")
    resp.headers["Cache-Control"] = "no-store"
    return resp
