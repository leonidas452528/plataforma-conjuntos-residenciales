"""Comunicados: la administración los redacta y publica; el residente los lee en el portal y confirma
"enterado" cuando requieren acuse. También se imprimen para la cartelera.

Un comunicado publicado no se edita (queda como se envió); solo se archiva.
"""
import asyncio
from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from comun import ALCANCE_UNIDAD as _ALCANCE_UNIDAD, SQL_VISIBLES, conjunto_de, pagina, plantillas, usuario_actual
from db import row, rows
from portal import _pag, residente

router = APIRouter()

# =============================== ADMINISTRACIÓN ======================================
@router.get("/c/{slug}/comunicados")
async def lista(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    filas = await rows(
        f"""SELECT c.id, c.titulo, c.alcance, c.torre, c.estado, c.requiere_acuse, c.publicado, c.creado, c.vence,
                   un.codigo AS unidad,
                   (SELECT count(*) FROM unidades u WHERE u.conjunto_id = c.conjunto_id AND {_ALCANCE_UNIDAD}) AS destinatarios,
                   (SELECT count(*) FROM comunicado_acuses a WHERE a.comunicado_id = c.id) AS acuses
            FROM comunicados c LEFT JOIN unidades un ON un.id = c.unidad_id
            WHERE c.conjunto_id = %s AND c.estado <> 'Archivado'
            ORDER BY (c.estado = 'Borrador') DESC, coalesce(c.publicado, c.creado) DESC LIMIT 100""", (c["id"],))
    return await pagina(request, "comunicados.html", u, c, lista=filas, aviso=request.session.pop("aviso", None))


async def _torres(c):
    return [r["torre"] for r in await rows(
        "SELECT DISTINCT torre FROM unidades WHERE conjunto_id = %s AND torre <> '' ORDER BY torre", (c["id"],))]


@router.get("/c/{slug}/comunicados/nuevo")
async def nuevo_form(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "comunicado_form.html", u, c, torres=await _torres(c), f={"alcance": "todos"}, error=None)


@router.post("/c/{slug}/comunicados/nuevo")
async def nuevo_crear(request: Request, titulo: str = Form(...), cuerpo: str = Form(...), alcance: str = Form("todos"),
                      torre: str = Form(""), unidad: str = Form(""), requiere_acuse: str = Form(""),
                      vence: str = Form(""), accion: str = Form("borrador"),
                      c=Depends(conjunto_de), u=Depends(usuario_actual)):
    f = dict(titulo=titulo.strip()[:150], cuerpo=cuerpo.strip()[:6000], alcance=alcance, torre=torre.strip(),
             unidad=unidad.strip(), requiere_acuse=requiere_acuse == "si", vence=vence)

    async def error(msg):
        return await pagina(request, "comunicado_form.html", u, c, torres=await _torres(c), f=f, error=msg)
    if alcance not in ("todos", "torre", "unidad"):
        raise HTTPException(400)
    if not f["titulo"] or not f["cuerpo"]:
        return await error("Escribe el título y el texto del comunicado.")
    uid, tor = None, None
    if alcance == "torre":
        if f["torre"] not in await _torres(c):
            return await error("Elige una torre del conjunto.")
        tor = f["torre"]
    elif alcance == "unidad":
        r = await row("SELECT id FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], f["unidad"]))
        if not r:
            return await error(f"El apartamento {f['unidad']} no existe en este conjunto.")
        uid = r["id"]
    try:
        vence_d = date.fromisoformat(vence) if vence else None
    except ValueError:
        return await error("La fecha de vencimiento no es válida.")
    publicar = accion == "publicar"
    r = await row(
        """INSERT INTO comunicados (conjunto_id, titulo, cuerpo, alcance, torre, unidad_id, requiere_acuse, vence,
                                    estado, creado_por, publicado)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING id""",
        (c["id"], f["titulo"], f["cuerpo"], alcance, tor, uid, f["requiere_acuse"], vence_d,
         "Publicado" if publicar else "Borrador", u["email"], publicar))
    request.session["aviso"] = "Comunicado publicado: ya lo ven los residentes en el portal." if publicar else "Borrador guardado."
    return RedirectResponse(f"/c/{c['slug']}/comunicados/{r['id']}", 303)


async def _comunicado(c, ident):
    k = await row("""SELECT c.*, un.codigo AS unidad FROM comunicados c LEFT JOIN unidades un ON un.id = c.unidad_id
                     WHERE c.conjunto_id = %s AND c.id = %s""", (c["id"], ident))
    if not k:
        raise HTTPException(404)
    return k


@router.get("/c/{slug}/comunicados/{ident}")
async def detalle(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _comunicado(c, ident)
    dest, pendientes = await asyncio.gather(
        row(f"""SELECT count(*) AS total,
                       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM comunicado_acuses a
                                        WHERE a.comunicado_id = %s AND a.unidad_id = u.id)) AS enterados
                FROM unidades u JOIN comunicados c ON c.id = %s WHERE u.conjunto_id = %s AND {_ALCANCE_UNIDAD}""",
            (ident, ident, c["id"])),
        rows(f"""SELECT u.codigo, p.nombre FROM unidades u JOIN comunicados c ON c.id = %s
                 LEFT JOIN personas p ON p.unidad_id = u.id AND p.rol = 'propietario' AND p.principal
                 WHERE u.conjunto_id = %s AND {_ALCANCE_UNIDAD}
                   AND NOT EXISTS (SELECT 1 FROM comunicado_acuses a WHERE a.comunicado_id = c.id AND a.unidad_id = u.id)
                 ORDER BY u.torre, u.piso, u.codigo""", (ident, c["id"])) if k["requiere_acuse"] else asyncio.sleep(0, result=[]))
    return await pagina(request, "comunicado_detalle.html", u, c, k=k, dest=dest, pendientes=pendientes,
                        aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/comunicados/{ident}/estado")
async def cambiar_estado(request: Request, ident: int, accion: str = Form(...),
                         c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _comunicado(c, ident)
    destino = RedirectResponse(f"/c/{c['slug']}/comunicados/{ident}", 303)
    if accion == "publicar" and k["estado"] == "Borrador":
        await row("UPDATE comunicados SET estado = 'Publicado', publicado = now() WHERE id = %s RETURNING id", (ident,))
        request.session["aviso"] = "Comunicado publicado: ya lo ven los residentes en el portal."
    elif accion == "archivar" and k["estado"] == "Publicado":
        await row("UPDATE comunicados SET estado = 'Archivado' WHERE id = %s RETURNING id", (ident,))
        request.session["aviso"] = "Comunicado archivado: los residentes dejan de verlo."
    elif accion == "eliminar" and k["estado"] == "Borrador":  # solo lo que nunca se publicó
        await row("DELETE FROM comunicados WHERE id = %s RETURNING id", (ident,))
        request.session["aviso"] = "Borrador eliminado."
        return RedirectResponse(f"/c/{c['slug']}/comunicados", 303)
    else:
        request.session["aviso"] = "Esa acción no aplica al estado actual del comunicado."
    return destino


@router.get("/c/{slug}/comunicados/{ident}/cartelera")
async def cartelera(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _comunicado(c, ident)
    if k["estado"] == "Borrador":
        raise HTTPException(400, "Publica el comunicado antes de imprimirlo.")
    return plantillas.TemplateResponse(request, "comunicado_cartelera.html", {"c": c, "k": k, "hoy": date.today()})


# ================================== RESIDENTE =========================================
@router.get("/r/{slug}/comunicado/{ident}")
async def r_ver(request: Request, ident: int, r=Depends(residente)):
    k = await row(SQL_VISIBLES.replace("c.id, c.titulo, c.publicado,", "c.id, c.titulo, c.cuerpo, c.publicado,")
                  + " AND c.id = %s", (r["unidad_id"], ident))
    if not k:
        raise HTTPException(404)
    return _pag(request, "portal_comunicado.html", r, k=k, aviso=request.session.pop("aviso", None))


@router.post("/r/{slug}/comunicado/{ident}/enterado")
async def r_enterado(request: Request, ident: int, r=Depends(residente)):
    k = await row(SQL_VISIBLES + " AND c.id = %s", (r["unidad_id"], ident))
    if not k:
        raise HTTPException(404)
    await row("""INSERT INTO comunicado_acuses (comunicado_id, unidad_id) VALUES (%s, %s)
                 ON CONFLICT DO NOTHING RETURNING comunicado_id""", (ident, r["unidad_id"]))
    request.session["aviso"] = "Quedó registrado que estás enterado."
    return RedirectResponse(f"/r/{r['slug']}/comunicado/{ident}", 303)
