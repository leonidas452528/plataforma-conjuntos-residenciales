"""Controles y protocolos (proceso 9).

Protocolo 'Simple': un solo checklist por ejecución.
Protocolo 'Con_Aprobacion_Antes_Despues' (p. ej. mudanzas): solicitud → aprobación → checklist antes → evento →
checklist después → comparación automática → resultado por correo → si hay daños, se solicita el descuento de la
garantía. El descuento contable queda pendiente de integrarse con el proceso financiero (así lo define la especificación).
"""
import asyncio
import json
import re
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

import cartas
from comun import conjunto_de, pagina, usuario_actual
from db import row, rows

router = APIRouter()
ESCALA = ["Bueno", "Regular", "Malo"]
RANGO = {"Bueno": 2, "Regular": 1, "Malo": 0}


def comparar(antes: list[dict], despues: list[dict]) -> list[dict]:
    """Ítems cuya calificación empeoró entre el antes y el después."""
    previo = {a["item"]: a for a in antes}
    danos = []
    for d in despues:
        a = previo.get(d["item"])
        if a and RANGO[d["calificacion"]] < RANGO[a["calificacion"]]:
            danos.append({"item": d["item"], "antes": a["calificacion"], "despues": d["calificacion"],
                          "observacion": d.get("observacion") or ""})
    return danos


def _items(texto: str) -> list[str]:
    return list(dict.fromkeys(p.strip()[:120] for p in re.split(r"[\n;]", texto or "") if p.strip()))[:50]


def _volver(request, c, ruta, texto):
    request.session["aviso"] = texto
    return RedirectResponse(f"/c/{c['slug']}{ruta}", 303)


# ================================ CATÁLOGO ============================================
@router.get("/c/{slug}/protocolos")
async def catalogo(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    prots, ctrl = await asyncio.gather(
        rows("SELECT * FROM protocolos WHERE conjunto_id = %s ORDER BY activo DESC, nombre", (c["id"],)),
        rows("""SELECT k.codigo, k.fase, k.aprobacion, k.fecha_programada, k.solicitante, k.danos, k.descuento_solicitado,
                       p.nombre AS protocolo, un.codigo AS unidad
                FROM controles k JOIN protocolos p ON p.id = k.protocolo_id LEFT JOIN unidades un ON un.id = k.unidad_id
                WHERE k.conjunto_id = %s ORDER BY (k.fase = 'Cerrado'), k.fecha_programada DESC LIMIT 60""", (c["id"],)))
    return await pagina(request, "protocolos.html", u, c, prots=prots, ctrl=ctrl, hoy=date.today(),
                        aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/protocolos/nuevo")
async def nuevo_form(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "protocolo_form.html", u, c, f={"tipo": "Simple"}, error=None)


@router.post("/c/{slug}/protocolos/nuevo")
async def nuevo_crear(request: Request, nombre: str = Form(...), tipo: str = Form(...), periodicidad: str = Form(""),
                      dias_anticipacion: int = Form(0), checklist: str = Form(...), c=Depends(conjunto_de),
                      u=Depends(usuario_actual)):
    items = _items(checklist)
    f = dict(nombre=nombre.strip()[:120], tipo=tipo, periodicidad=periodicidad.strip()[:60],
             dias_anticipacion=dias_anticipacion, checklist=checklist)

    async def error(msg):
        return await pagina(request, "protocolo_form.html", u, c, f=f, error=msg)
    if not f["nombre"] or tipo not in ("Simple", "Con_Aprobacion_Antes_Despues"):
        return await error("Escribe el nombre y elige el tipo de protocolo.")
    if not items:
        return await error("Agrega al menos un ítem al checklist, uno por línea.")
    if not 0 <= dias_anticipacion <= 90:
        return await error("Los días de anticipación van de 0 a 90.")
    n = await row("SELECT count(*) + 1 AS n FROM protocolos WHERE conjunto_id = %s", (c["id"],))
    codigo = f"PROT-{n['n']:02d}"
    while await row("SELECT 1 FROM protocolos WHERE conjunto_id = %s AND codigo = %s", (c["id"], codigo)):
        codigo += "X"
    await row("""INSERT INTO protocolos (conjunto_id, codigo, nombre, tipo, periodicidad, dias_anticipacion, checklist)
                 VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
              (c["id"], codigo, f["nombre"], tipo, f["periodicidad"] or None, dias_anticipacion,
               json.dumps(items, ensure_ascii=False)))
    return _volver(request, c, "/protocolos", f"Protocolo «{f['nombre']}» creado con {len(items)} ítems.")


# ================================ SOLICITUD ===========================================
async def _protocolo(c, codigo):
    p = await row("SELECT * FROM protocolos WHERE conjunto_id = %s AND codigo = %s AND activo", (c["id"], codigo))
    if not p:
        raise HTTPException(404)
    return p


@router.get("/c/{slug}/protocolos/{codigo}/solicitar")
async def solicitar_form(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "protocolo_solicitar.html", u, c, p=await _protocolo(c, codigo), f={}, error=None,
                        hoy=date.today())


@router.post("/c/{slug}/protocolos/{codigo}/solicitar")
async def solicitar(request: Request, codigo: str, unidad: str = Form(""), solicitante: str = Form(""),
                    fecha_programada: str = Form(...), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    p = await _protocolo(c, codigo)
    f = dict(unidad=unidad.strip(), solicitante=solicitante.strip()[:120], fecha_programada=fecha_programada)

    async def error(msg):
        return await pagina(request, "protocolo_solicitar.html", u, c, p=p, f=f, error=msg, hoy=date.today())
    try:
        fecha = date.fromisoformat(fecha_programada)
    except ValueError:
        return await error("Elige la fecha programada.")
    minima = date.today() + timedelta(days=p["dias_anticipacion"])
    if fecha < minima:
        return await error(f"Este protocolo exige {p['dias_anticipacion']} días de anticipación: la fecha mínima es "
                           f"{minima.strftime('%d/%m/%Y')}.")
    uid = None
    if f["unidad"]:
        un = await row("SELECT id FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], f["unidad"]))
        if not un:
            return await error(f"El apartamento {f['unidad']} no existe en este conjunto.")
        uid = un["id"]
    elif p["tipo"] == "Con_Aprobacion_Antes_Despues":
        return await error("Indica el apartamento que hace la solicitud.")
    con_aprob = p["tipo"] == "Con_Aprobacion_Antes_Despues"
    n = await row("SELECT count(*) + 1 AS n FROM controles WHERE conjunto_id = %s", (c["id"],))
    cod = f"CTL-{datetime.now():%Y%m%d}-{n['n']:03d}"
    await row(
        """INSERT INTO controles (conjunto_id, protocolo_id, codigo, unidad_id, solicitante, fecha_programada, aprobacion, fase, creado_por)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (c["id"], p["id"], cod, uid, f["solicitante"] or None, fecha, "Pendiente" if con_aprob else "Aprobado",
         "Solicitud" if con_aprob else "Checklist_Antes", u["email"]))
    return _volver(request, c, f"/controles/{cod}", f"Solicitud registrada: {cod}.")


# ================================ EJECUCIÓN ===========================================
async def _control(c, codigo):
    k = await row("""SELECT k.*, p.nombre AS protocolo, p.tipo, p.checklist, un.codigo AS unidad, un.id AS uid
                     FROM controles k JOIN protocolos p ON p.id = k.protocolo_id LEFT JOIN unidades un ON un.id = k.unidad_id
                     WHERE k.conjunto_id = %s AND k.codigo = %s""", (c["id"], codigo))
    if not k:
        raise HTTPException(404)
    return k


@router.get("/c/{slug}/controles/{codigo}")
async def control(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "control.html", u, c, k=await _control(c, codigo), escala=ESCALA,
                        aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/controles/{codigo}/aprobacion")
async def aprobacion(request: Request, codigo: str, accion: str = Form(...), nota: str = Form(""),
                     c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _control(c, codigo)
    if k["fase"] != "Solicitud" or accion not in ("aprobar", "rechazar"):
        return _volver(request, c, f"/controles/{codigo}", "Esa acción no aplica al estado actual.")
    if accion == "rechazar" and not nota.strip():
        return _volver(request, c, f"/controles/{codigo}", "Para rechazar, escribe el motivo.")
    ok = accion == "aprobar"
    await row("UPDATE controles SET aprobacion = %s, fase = %s, nota = %s WHERE id = %s RETURNING id",
              ("Aprobado" if ok else "Rechazado", "Checklist_Antes" if ok else "Cerrado", nota.strip()[:500] or None, k["id"]))
    return _volver(request, c, f"/controles/{codigo}", "Solicitud aprobada: ya se puede hacer el checklist de antes." if ok
                   else "Solicitud rechazada.")


def _leer_resultados(form, items) -> list[dict] | None:
    res = []
    for i, item in enumerate(items):
        cal = (form.get(f"r.{i}") or "").strip()
        if cal not in RANGO:
            return None
        res.append({"item": item, "calificacion": cal, "observacion": (form.get(f"o.{i}") or "").strip()[:300]})
    return res


@router.post("/c/{slug}/controles/{codigo}/checklist")
async def checklist(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await _control(c, codigo)
    form = await request.form()
    destino = f"/controles/{codigo}"
    if k["fase"] not in ("Checklist_Antes", "Checklist_Despues"):
        return _volver(request, c, destino, "Este control no está en una fase de checklist.")
    res = _leer_resultados(form, k["checklist"])
    if res is None:
        return _volver(request, c, destino, "Califica todos los ítems antes de guardar.")
    if k["fase"] == "Checklist_Antes":
        sigue_despues = k["tipo"] == "Con_Aprobacion_Antes_Despues"
        await row("UPDATE controles SET antes = %s, fase = %s WHERE id = %s RETURNING id",
                  (json.dumps(res, ensure_ascii=False), "Checklist_Despues" if sigue_despues else "Cerrado", k["id"]))
        return _volver(request, c, destino, "Checklist de antes guardado. Cuando termine el evento, haz el de después."
                       if sigue_despues else "Checklist guardado y control cerrado.")
    danos = comparar(k["antes"] or [], res)
    await row("""UPDATE controles SET despues = %s, danos = %s, fase = 'Cerrado', descuento_solicitado = %s WHERE id = %s
                 RETURNING id""", (json.dumps(res, ensure_ascii=False), json.dumps(danos, ensure_ascii=False),
                                   bool(danos), k["id"]))
    enviado = await _correo_resultado(c, k, danos)
    msg = (f"Control cerrado. Se detectaron {len(danos)} daños: queda solicitado el descuento de la garantía "
           "(la parte contable está pendiente de integrarse). ") if danos else "Control cerrado sin daños. "
    return _volver(request, c, destino, msg + enviado)


async def _correo_resultado(c, k, danos) -> str:
    """Avisa el resultado al residente. En modo prueba va solo a la dirección de pruebas."""
    cfg = cartas.leer_correo(c["slug"])
    if not cfg:
        return "No se envió correo: no hay cuenta de correo conectada."
    p = await row("SELECT correo FROM personas WHERE unidad_id = %s AND rol = 'propietario' AND principal", (k["uid"],)) if k["uid"] else None
    real = p["correo"] if p else None
    destino = c.get("correo_pruebas") or real
    if not destino:
        return "No se envió correo: el apartamento no tiene correo registrado."
    cuerpo = (f"Cordial saludo,\n\nSe completó la validación del protocolo «{k['protocolo']}» del apartamento {k['unidad']}.\n\n")
    if danos:
        cuerpo += "Se encontraron novedades frente al estado inicial:\n" + "\n".join(
            f" - {d['item']}: de {d['antes']} a {d['despues']}" + (f" ({d['observacion']})" if d["observacion"] else "") for d in danos)
        cuerpo += "\n\nLa administración gestionará el descuento correspondiente de la garantía.\n"
    else:
        cuerpo += "No se encontraron novedades en las zonas comunes revisadas. Gracias por su cuidado.\n"
    m = EmailMessage()
    m["From"] = formataddr((c["nombre"], cfg["usuario"]))
    m["To"] = destino
    m["Subject"] = ("[PRUEBA] " if c.get("correo_pruebas") else "") + f"Resultado de la validación — {k['protocolo']}"
    m.set_content((f"*** CORREO DE PRUEBA *** En producción iría a: {real or 'sin correo'}.\n\n" if c.get("correo_pruebas") else "")
                  + cuerpo + f"\nAtentamente,\nAdministración — {c['nombre']}\n")
    try:
        res = await asyncio.to_thread(cartas.enviar_lote, cfg, [m])
        ok = res[0] is None
    except cartas.ErrorCarta:
        ok = False
    if ok:
        await row("UPDATE controles SET correo = %s WHERE id = %s RETURNING id", (destino, k["id"]))
    return "Resultado enviado por correo." if ok else "No se pudo enviar el correo; el resultado queda registrado aquí."
