"""Plan de mantenimiento (procesos 11 y 12): hoja de vida de equipos, bitácora, cronograma, proveedores,
reportes que se clasifican en monitoreo u orden de servicio, y cierre de órdenes que alimenta la bitácora y la
hoja de vida.

Reglas de la especificación:
  · próximo mantenimiento = último (o instalación) + frecuencia del tipo de equipo;
  · un reporte sin cambio de piezas ni reparación crea un monitoreo; con reparación o cambio, una orden de servicio
    con proveedor sugerido (por tipo de servicio y contrato vigente) y prioridad según la tabla del conjunto;
  · al cerrar una orden, la labor ejecutada pasa a la bitácora y a las piezas cambiadas del equipo.
"""
import asyncio
import json
import re
import unicodedata
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

import urgencia
from comun import conjunto_de, pagina, usuario_actual
from db import pool, row, rows

router = APIRouter()
AVISO_DIAS = 15  # un equipo está "próximo" cuando le faltan 15 días o menos
NIVELES = ["Muy Alta", "Alta", "Media", "Baja"]

# Palabras que indican reparación o cambio (→ orden de servicio) frente a observación (→ monitoreo).
_REPARACION = ["cambio", "cambiar", "cambiaron", "reparar", "reparacion", "reponer", "reposicion", "reemplazar",
               "reemplazo", "dano", "danado", "averia", "averiado", "falla", "fallo", "no funciona", "no sirve",
               "roto", "rota", "fuga", "se quemo", "quemado", "atascado", "trabado"]


def _n(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def clasificar(texto: str) -> str:
    """'orden' si el reporte habla de reparar, cambiar o fallas; 'monitoreo' si solo observa."""
    t = _n(texto)
    return "orden" if any(re.search(r"\b" + re.escape(p) + r"\b", t) for p in _REPARACION) else "monitoreo"


def estado_mantenimiento(proximo: date | None, hoy: date | None = None) -> str:
    hoy = hoy or date.today()
    if proximo is None:
        return "Sin fecha base"
    if proximo < hoy:
        return "Vencido"
    return "Próximo" if proximo <= hoy + timedelta(days=AVISO_DIAS) else "Al día"


def _prioridad_sugerida(texto: str, nivel_texto: int, prio: list) -> int | None:
    """Id de la condición de la tabla que mejor describe el reporte. Riesgo para personas es 'Muy Alta'; una falla
    o daño sin riesgo es 'Alta'; el resto, 'Media'. Es solo una sugerencia: quien crea la orden elige."""
    t = _n(texto)
    riesgo_personas = bool(re.search(r"\b(riesgo|peligro|peligroso|atrapad\w*|personas|incendio|emergencia|herid\w*)\b", t))
    objetivo = "Muy Alta" if (nivel_texto >= 1 and riesgo_personas) or nivel_texto == 2 else \
               "Alta" if nivel_texto >= 1 else "Media"
    for p in prio:
        if p["nivel"] == objetivo:
            return p["id"]
    return prio[0]["id"] if prio else None


def _piezas(texto: str) -> list[str]:
    return [p.strip()[:80] for p in re.split(r"[,\n;]", texto or "") if p.strip()][:20]


def _fecha(s: str, defecto: date | None = None) -> date | None:
    try:
        return date.fromisoformat(s) if s else defecto
    except ValueError:
        return defecto


SQL_EQUIPOS = """
    SELECT e.*, t.frecuencia_dias,
           coalesce(e.ultimo_mantenimiento, e.fecha_instalacion) AS base,
           coalesce(e.ultimo_mantenimiento, e.fecha_instalacion) + t.frecuencia_dias AS proximo
    FROM equipos e LEFT JOIN tipos_equipo t ON t.conjunto_id = e.conjunto_id AND t.nombre = e.tipo
    WHERE e.conjunto_id = %s AND e.activo"""


async def _equipo(c, codigo):
    e = await row(SQL_EQUIPOS + " AND e.codigo = %s", (c["id"], codigo))
    if not e:
        raise HTTPException(404)
    e["estado_mant"] = estado_mantenimiento(e["proximo"])
    return e


def _volver(request, c, ruta, texto):
    request.session["aviso"] = texto
    return RedirectResponse(f"/c/{c['slug']}/mantenimiento{ruta}", 303)


# =================================== PANEL =============================================
@router.get("/c/{slug}/mantenimiento")
async def panel(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    equipos, ordenes, monit = await asyncio.gather(
        rows(SQL_EQUIPOS + " ORDER BY proximo NULLS LAST, e.codigo", (c["id"],)),
        rows("""SELECT o.codigo, o.motivo, o.prioridad, o.estado, o.plazo_ejecucion, e.codigo AS equipo
                FROM ordenes_servicio o JOIN equipos e ON e.id = o.equipo_id
                WHERE o.conjunto_id = %s AND o.estado IN ('Abierta', 'En ejecución')
                ORDER BY array_position(ARRAY['Muy Alta','Alta','Media','Baja'], o.prioridad), o.fecha_solicitud""", (c["id"],)),
        row("SELECT count(*) AS n FROM monitoreos WHERE conjunto_id = %s AND activo", (c["id"],)))
    for e in equipos:
        e["estado_mant"] = estado_mantenimiento(e["proximo"])
    kpi = {"equipos": len(equipos), "vencidos": sum(e["estado_mant"] == "Vencido" for e in equipos),
           "proximos": sum(e["estado_mant"] == "Próximo" for e in equipos), "ordenes": len(ordenes), "monitoreos": monit["n"],
           "garantia": sum(1 for e in equipos if e["garantia_hasta"] and e["garantia_hasta"] < date.today() + timedelta(days=60))}
    return await pagina(request, "mant_panel.html", u, c, equipos=equipos, ordenes=ordenes, kpi=kpi,
                        aviso=request.session.pop("aviso", None), hoy=date.today())


# ================================== EQUIPOS ============================================
@router.get("/c/{slug}/mantenimiento/equipos/nuevo")
async def equipo_nuevo(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    tipos = await rows("SELECT nombre FROM tipos_equipo WHERE conjunto_id = %s ORDER BY nombre", (c["id"],))
    return await pagina(request, "mant_equipo_form.html", u, c, tipos=tipos, f={}, error=None)


@router.post("/c/{slug}/mantenimiento/equipos/nuevo")
async def equipo_crear(request: Request, codigo: str = Form(...), tipo: str = Form(...), marca: str = Form(""),
                       modelo: str = Form(""), serial: str = Form(""), fecha_instalacion: str = Form(""),
                       ubicacion: str = Form(""), proveedor_instalador: str = Form(""), garantia_hasta: str = Form(""),
                       especificaciones: str = Form(""), ultimo_mantenimiento: str = Form(""),
                       c=Depends(conjunto_de), u=Depends(usuario_actual)):
    f = dict(codigo=codigo.strip().upper()[:30], tipo=tipo, marca=marca.strip()[:80], modelo=modelo.strip()[:80],
             serial=serial.strip()[:80], fecha_instalacion=fecha_instalacion, ubicacion=ubicacion.strip()[:120],
             proveedor_instalador=proveedor_instalador.strip()[:120], garantia_hasta=garantia_hasta,
             especificaciones=especificaciones.strip()[:2000], ultimo_mantenimiento=ultimo_mantenimiento)
    tipos = await rows("SELECT nombre FROM tipos_equipo WHERE conjunto_id = %s ORDER BY nombre", (c["id"],))

    async def error(msg):
        return await pagina(request, "mant_equipo_form.html", u, c, tipos=tipos, f=f, error=msg)
    if not f["codigo"] or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*", f["codigo"]):
        return await error("El código del equipo solo lleva letras, números y guiones. Por ejemplo ASC-01.")
    if tipo not in [t["nombre"] for t in tipos]:
        return await error("Elige un tipo de equipo de la lista. Si falta, agrégalo en Catálogos.")
    if await row("SELECT 1 FROM equipos WHERE conjunto_id = %s AND codigo = %s", (c["id"], f["codigo"])):
        return await error(f"Ya existe un equipo con el código {f['codigo']}.")
    await row(
        """INSERT INTO equipos (conjunto_id, codigo, tipo, marca, modelo, serial, fecha_instalacion, ubicacion,
                               proveedor_instalador, garantia_hasta, especificaciones, ultimo_mantenimiento)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (c["id"], f["codigo"], tipo, f["marca"] or None, f["modelo"] or None, f["serial"] or None,
         _fecha(fecha_instalacion), f["ubicacion"] or None, f["proveedor_instalador"] or None, _fecha(garantia_hasta),
         f["especificaciones"] or None, _fecha(ultimo_mantenimiento)))
    return _volver(request, c, f"/equipos/{f['codigo']}", "Equipo registrado.")


@router.get("/c/{slug}/mantenimiento/equipos/{codigo}")
async def equipo_ficha(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    e = await _equipo(c, codigo)
    bit, ords, mon = await asyncio.gather(
        rows("""SELECT * FROM bitacora_mantenimiento WHERE equipo_id = %s ORDER BY fecha DESC, id DESC LIMIT 50""", (e["id"],)),
        rows("SELECT codigo, motivo, prioridad, estado, fecha_solicitud FROM ordenes_servicio WHERE equipo_id = %s "
             "ORDER BY creado DESC LIMIT 20", (e["id"],)),
        rows("SELECT id, motivo, periodicidad, activo, fecha_inicio FROM monitoreos WHERE equipo_id = %s ORDER BY id DESC",
             (e["id"],)))
    return await pagina(request, "mant_equipo.html", u, c, e=e, bitacora=bit, ordenes=ords, monitoreos=mon,
                        aviso=request.session.pop("aviso", None), hoy=date.today())


@router.post("/c/{slug}/mantenimiento/equipos/{codigo}/bitacora")
async def bitacora_registrar(request: Request, codigo: str, tipo: str = Form(...), fecha: str = Form(""),
                             descripcion: str = Form(...), piezas: str = Form(""), tecnico: str = Form(""),
                             proveedor: str = Form(""), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    e = await _equipo(c, codigo)
    f = _fecha(fecha, date.today())
    if tipo not in ("Preventivo", "Correctivo") or not descripcion.strip():
        return _volver(request, c, f"/equipos/{codigo}", "Elige el tipo de mantenimiento y describe lo que se hizo.")
    if f > date.today():
        return _volver(request, c, f"/equipos/{codigo}", "La fecha del mantenimiento no puede ser futura.")
    pz = _piezas(piezas)
    async with pool.connection() as cx:
        await cx.execute(
            """INSERT INTO bitacora_mantenimiento (conjunto_id, equipo_id, tipo, fecha, descripcion, piezas, tecnico,
                                                   proveedor, creado_por) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (c["id"], e["id"], tipo, f, descripcion.strip()[:2000], json.dumps(pz), tecnico.strip()[:80] or None,
             proveedor.strip()[:120] or None, u["email"]))
        if pz:
            await cx.execute(
                "UPDATE equipos SET historial = historial || %s::jsonb WHERE id = %s",
                (json.dumps([{"fecha": f.isoformat(), "detalle": descripcion.strip()[:300], "piezas": pz}]), e["id"]))
        await cx.execute("UPDATE equipos SET ultimo_mantenimiento = greatest(coalesce(ultimo_mantenimiento, %s), %s) WHERE id = %s",
                         (f, f, e["id"]))
    return _volver(request, c, f"/equipos/{codigo}", "Mantenimiento registrado. El próximo se recalculó.")


# ================================ CRONOGRAMA ===========================================
@router.get("/c/{slug}/mantenimiento/cronograma")
async def cronograma(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    equipos = await rows(SQL_EQUIPOS + " AND t.frecuencia_dias IS NOT NULL ORDER BY e.codigo", (c["id"],))
    hoy, fin = date.today(), date.today() + timedelta(days=365)
    meses: dict[tuple, list] = {}
    for e in equipos:
        if e["proximo"] is None:
            continue
        f, paso = e["proximo"], timedelta(days=e["frecuencia_dias"])
        if f < hoy:  # atrasado: aparece este mes, y de ahí en adelante sigue la frecuencia
            meses.setdefault((hoy.year, hoy.month), []).append({"fecha": f, "equipo": e, "atrasado": True})
            f = hoy
        while f <= fin:
            meses.setdefault((f.year, f.month), []).append({"fecha": f, "equipo": e, "atrasado": False})
            f += paso
    ordenado = [{"anio": a, "mes": m, "items": sorted(v, key=lambda x: (x["fecha"], x["equipo"]["codigo"]))}
                for (a, m), v in sorted(meses.items())]
    return await pagina(request, "mant_cronograma.html", u, c, meses=ordenado, sin_tipo=len(equipos) == 0,
                        generado=datetime.now())


# ================================ CATÁLOGOS ============================================
@router.get("/c/{slug}/mantenimiento/catalogos")
async def catalogos(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    tipos, provs, prio = await asyncio.gather(
        rows("""SELECT t.*, (SELECT count(*) FROM equipos e WHERE e.conjunto_id = t.conjunto_id AND e.tipo = t.nombre AND e.activo) AS equipos
                FROM tipos_equipo t WHERE conjunto_id = %s ORDER BY nombre""", (c["id"],)),
        rows("SELECT * FROM proveedores WHERE conjunto_id = %s ORDER BY tipo_servicio, nombre", (c["id"],)),
        rows("SELECT * FROM prioridades_mantenimiento WHERE conjunto_id = %s ORDER BY orden", (c["id"],)))
    return await pagina(request, "mant_catalogos.html", u, c, tipos=tipos, provs=provs, prio=prio, niveles=NIVELES,
                        aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/mantenimiento/catalogos/tipo")
async def tipo_guardar(request: Request, nombre: str = Form(...), frecuencia_dias: int = Form(...),
                       descripcion: str = Form(""), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    nombre = nombre.strip()[:80]
    if not nombre or not 1 <= frecuencia_dias <= 3650:
        return _volver(request, c, "/catalogos", "Escribe el nombre y una frecuencia entre 1 y 3650 días.")
    await row("""INSERT INTO tipos_equipo (conjunto_id, nombre, frecuencia_dias, descripcion) VALUES (%s,%s,%s,%s)
                 ON CONFLICT (conjunto_id, nombre) DO UPDATE SET frecuencia_dias = EXCLUDED.frecuencia_dias,
                 descripcion = EXCLUDED.descripcion RETURNING nombre""",
              (c["id"], nombre, frecuencia_dias, descripcion.strip()[:300] or None))
    return _volver(request, c, "/catalogos", f"Tipo «{nombre}» guardado: mantenimiento cada {frecuencia_dias} días.")


@router.post("/c/{slug}/mantenimiento/catalogos/proveedor")
async def proveedor_guardar(request: Request, nombre: str = Form(...), tipo_servicio: str = Form(...),
                            contacto: str = Form(""), telefono: str = Form(""), correo: str = Form(""),
                            contrato_vigente: str = Form(""), fecha_fin_contrato: str = Form(""),
                            c=Depends(conjunto_de), u=Depends(usuario_actual)):
    if not nombre.strip() or not tipo_servicio.strip():
        return _volver(request, c, "/catalogos", "Escribe el nombre y el tipo de servicio del proveedor.")
    await row("""INSERT INTO proveedores (conjunto_id, nombre, tipo_servicio, contacto, telefono, correo, contrato_vigente,
                                          fecha_fin_contrato) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
              (c["id"], nombre.strip()[:120], tipo_servicio.strip()[:80], contacto.strip()[:80] or None,
               telefono.strip()[:30] or None, correo.strip()[:120] or None, contrato_vigente == "si", _fecha(fecha_fin_contrato)))
    return _volver(request, c, "/catalogos", "Proveedor agregado.")


@router.post("/c/{slug}/mantenimiento/catalogos/proveedor/{ident}")
async def proveedor_actualizar(request: Request, ident: int, accion: str = Form(...), c=Depends(conjunto_de),
                               u=Depends(usuario_actual)):
    vigente = accion == "activar"
    r = await row("UPDATE proveedores SET contrato_vigente = %s WHERE conjunto_id = %s AND id = %s RETURNING nombre",
                  (vigente, c["id"], ident))
    if not r:
        raise HTTPException(404)
    return _volver(request, c, "/catalogos", f"Contrato de {r['nombre']}: {'vigente' if vigente else 'no vigente'}.")


@router.post("/c/{slug}/mantenimiento/catalogos/prioridad")
async def prioridad_guardar(request: Request, condicion: str = Form(...), nivel: str = Form(...),
                            c=Depends(conjunto_de), u=Depends(usuario_actual)):
    if not condicion.strip() or nivel not in NIVELES:
        raise HTTPException(400)
    await row("""INSERT INTO prioridades_mantenimiento (conjunto_id, orden, condicion, nivel)
                 VALUES (%s, (SELECT coalesce(max(orden), 0) + 1 FROM prioridades_mantenimiento WHERE conjunto_id = %s), %s, %s)
                 RETURNING id""", (c["id"], c["id"], condicion.strip()[:300], nivel))
    return _volver(request, c, "/catalogos", "Condición de prioridad agregada.")


# ============================ REPORTE → ORDEN O MONITOREO =============================
@router.get("/c/{slug}/mantenimiento/reporte")
async def reporte_form(request: Request, equipo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    eqs = await rows("SELECT codigo, tipo, ubicacion FROM equipos WHERE conjunto_id = %s AND activo ORDER BY codigo", (c["id"],))
    return await pagina(request, "mant_reporte.html", u, c, equipos=eqs, equipo=equipo, paso=1, error=None, texto="")


@router.post("/c/{slug}/mantenimiento/reporte")
async def reporte_clasificar(request: Request, equipo: str = Form(...), texto: str = Form(...),
                             c=Depends(conjunto_de), u=Depends(usuario_actual)):
    e = await _equipo(c, equipo)
    texto = texto.strip()[:3000]
    if len(texto) < 10:
        eqs = await rows("SELECT codigo, tipo, ubicacion FROM equipos WHERE conjunto_id = %s AND activo ORDER BY codigo", (c["id"],))
        return await pagina(request, "mant_reporte.html", u, c, equipos=eqs, equipo=equipo, paso=1, texto=texto,
                            error="Describe lo observado con un poco más de detalle.")
    sugerido = clasificar(texto)
    nivel_riesgo, _ = urgencia.evaluar(None, texto)
    provs, prio = await asyncio.gather(
        rows("""SELECT * FROM proveedores WHERE conjunto_id = %s AND contrato_vigente
                AND (lower(tipo_servicio) = lower(%s) OR lower(%s) LIKE '%%' || lower(tipo_servicio) || '%%'
                     OR lower(tipo_servicio) LIKE '%%' || lower(%s) || '%%')
                ORDER BY nombre""", (c["id"], e["tipo"], e["tipo"], e["tipo"].split()[0])),
        rows("SELECT * FROM prioridades_mantenimiento WHERE conjunto_id = %s ORDER BY orden", (c["id"],)))
    sug_prio = _prioridad_sugerida(texto, nivel_riesgo, prio)
    todos = await rows("SELECT * FROM proveedores WHERE conjunto_id = %s AND contrato_vigente ORDER BY tipo_servicio, nombre", (c["id"],))
    return await pagina(request, "mant_reporte.html", u, c, equipos=[], equipo=equipo, e=e, paso=2, texto=texto,
                        sugerido=sugerido, provs=provs, todos_provs=todos, prio=prio, sug_prio=sug_prio, error=None)


@router.post("/c/{slug}/mantenimiento/reporte/crear")
async def reporte_crear(request: Request, equipo: str = Form(...), texto: str = Form(...), camino: str = Form(...),
                        motivo: str = Form(""), proveedor_id: str = Form(""), prioridad_id: str = Form(""),
                        plazo: str = Form(""), puntos: str = Form(""), periodicidad: str = Form("Semanal"),
                        c=Depends(conjunto_de), u=Depends(usuario_actual)):
    e = await _equipo(c, equipo)
    texto, motivo = texto.strip()[:3000], motivo.strip()[:200]
    if camino == "monitoreo":
        r = await row("""INSERT INTO monitoreos (conjunto_id, equipo_id, periodicidad, motivo) VALUES (%s,%s,%s,%s) RETURNING id""",
                      (c["id"], e["id"], periodicidad if periodicidad in ("Diaria", "Semanal", "Quincenal", "Mensual") else "Semanal",
                       motivo or texto[:200]))
        await row("INSERT INTO bitacora_monitoreo (monitoreo_id, observacion, responsable) VALUES (%s,%s,%s) RETURNING id",
                  (r["id"], texto, u["email"]))
        return _volver(request, c, f"/monitoreos", "Monitoreo creado con la primera observación registrada.")
    if camino != "orden":
        raise HTTPException(400)
    prov = await row("SELECT id, nombre FROM proveedores WHERE conjunto_id = %s AND id = %s",
                     (c["id"], int(proveedor_id))) if proveedor_id.isdigit() else None
    pr = await row("SELECT nivel FROM prioridades_mantenimiento WHERE conjunto_id = %s AND id = %s",
                   (c["id"], int(prioridad_id))) if prioridad_id.isdigit() else None
    if not pr:
        return _volver(request, c, f"/equipos/{equipo}", "Elige la condición que define la prioridad de la orden.")
    codigo = f"ORD-{datetime.now():%Y%m%d-%H%M%S}"
    await row(
        """INSERT INTO ordenes_servicio (conjunto_id, codigo, equipo_id, proveedor_id, motivo, reporte, prioridad,
                                         destinatario, plazo_ejecucion, puntos_requeridos, creado_por)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (c["id"], codigo, e["id"], prov["id"] if prov else None, motivo or texto[:200], texto, pr["nivel"],
         prov["nombre"] if prov else None, _fecha(plazo), puntos.strip()[:1000] or None, u["email"]))
    return _volver(request, c, f"/ordenes/{codigo}", f"Orden {codigo} creada con prioridad {pr['nivel']}.")


# ================================== ÓRDENES ============================================
@router.get("/c/{slug}/mantenimiento/ordenes")
async def ordenes(request: Request, estado: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    filtro, p = ("AND o.estado = %s", [c["id"], estado]) if estado in ("Abierta", "En ejecución", "Cerrada", "Cancelada") else ("", [c["id"]])
    lista = await rows(
        f"""SELECT o.codigo, o.motivo, o.prioridad, o.estado, o.fecha_solicitud, o.plazo_ejecucion, o.destinatario, e.codigo AS equipo
            FROM ordenes_servicio o JOIN equipos e ON e.id = o.equipo_id WHERE o.conjunto_id = %s {filtro}
            ORDER BY (o.estado IN ('Cerrada', 'Cancelada')), array_position(ARRAY['Muy Alta','Alta','Media','Baja'], o.prioridad),
                     o.fecha_solicitud DESC LIMIT 100""", p)
    return await pagina(request, "mant_ordenes.html", u, c, lista=lista, estado=estado, hoy=date.today(),
                        aviso=request.session.pop("aviso", None))


async def _orden(c, codigo):
    o = await row("""SELECT o.*, e.codigo AS equipo, e.tipo AS equipo_tipo, p.nombre AS proveedor_nombre
                     FROM ordenes_servicio o JOIN equipos e ON e.id = o.equipo_id
                     LEFT JOIN proveedores p ON p.id = o.proveedor_id
                     WHERE o.conjunto_id = %s AND o.codigo = %s""", (c["id"], codigo))
    if not o:
        raise HTTPException(404)
    return o


@router.get("/c/{slug}/mantenimiento/ordenes/{codigo}")
async def orden_ver(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "mant_orden.html", u, c, o=await _orden(c, codigo), hoy=date.today(),
                        aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/mantenimiento/ordenes/{codigo}/estado")
async def orden_estado(request: Request, codigo: str, accion: str = Form(...), c=Depends(conjunto_de),
                       u=Depends(usuario_actual)):
    o = await _orden(c, codigo)
    nuevo = {"ejecutar": ("En ejecución", ("Abierta",)), "cancelar": ("Cancelada", ("Abierta", "En ejecución"))}.get(accion)
    if not nuevo or o["estado"] not in nuevo[1]:
        return _volver(request, c, f"/ordenes/{codigo}", "Esa acción no aplica al estado actual de la orden.")
    await row("UPDATE ordenes_servicio SET estado = %s WHERE id = %s RETURNING id", (nuevo[0], o["id"]))
    return _volver(request, c, f"/ordenes/{codigo}", f"Orden {nuevo[0].lower()}.")


@router.post("/c/{slug}/mantenimiento/ordenes/{codigo}/cerrar")
async def orden_cerrar(request: Request, codigo: str, fecha_ejecucion: str = Form(...), detalle: str = Form(...),
                       piezas: str = Form(""), tecnico: str = Form(""), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    o = await _orden(c, codigo)
    f = _fecha(fecha_ejecucion)
    if o["estado"] not in ("Abierta", "En ejecución"):
        return _volver(request, c, f"/ordenes/{codigo}", "Esta orden ya está cerrada o cancelada.")
    if not f or f > date.today() or not detalle.strip():
        return _volver(request, c, f"/ordenes/{codigo}", "Para cerrarla, escribe la fecha real (no futura) y el detalle de la labor.")
    pz = _piezas(piezas)
    async with pool.connection() as cx:  # todo o nada: orden cerrada, bitácora y hoja de vida
        await cx.execute(
            """UPDATE ordenes_servicio SET estado = 'Cerrada', fecha_ejecucion = %s, detalle_labor = %s, piezas = %s
               WHERE id = %s""", (f, detalle.strip()[:2000], json.dumps(pz), o["id"]))
        await cx.execute(
            """INSERT INTO bitacora_mantenimiento (conjunto_id, equipo_id, tipo, fecha, descripcion, piezas, tecnico,
                                                   proveedor, orden_id, creado_por)
               VALUES (%s,%s,'Correctivo',%s,%s,%s,%s,%s,%s,%s)""",
            (c["id"], o["equipo_id"], f, detalle.strip()[:2000], json.dumps(pz), tecnico.strip()[:80] or None,
             o["proveedor_nombre"] or o["destinatario"], o["id"], u["email"]))
        await cx.execute(
            """UPDATE equipos SET ultimo_mantenimiento = greatest(coalesce(ultimo_mantenimiento, %s), %s),
                                  historial = historial || %s::jsonb WHERE id = %s""",
            (f, f, json.dumps([{"fecha": f.isoformat(), "orden": codigo, "detalle": detalle.strip()[:300], "piezas": pz}]),
             o["equipo_id"]))
    return _volver(request, c, f"/ordenes/{codigo}", "Orden cerrada: quedó en la bitácora y en la hoja de vida del equipo.")


# ================================= MONITOREO ===========================================
@router.get("/c/{slug}/mantenimiento/monitoreos")
async def monitoreos(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    lista = await rows(
        """SELECT m.*, e.codigo AS equipo, e.tipo,
                  (SELECT json_agg(json_build_object('fecha', b.fecha, 'observacion', b.observacion, 'responsable', b.responsable)
                                   ORDER BY b.fecha DESC, b.id DESC)
                   FROM (SELECT * FROM bitacora_monitoreo WHERE monitoreo_id = m.id ORDER BY fecha DESC, id DESC LIMIT 5) b) AS obs
           FROM monitoreos m JOIN equipos e ON e.id = m.equipo_id WHERE m.conjunto_id = %s
           ORDER BY m.activo DESC, m.id DESC""", (c["id"],))
    for m in lista:
        m["obs"] = [{**o, "fecha": date.fromisoformat(o["fecha"])} for o in (m["obs"] or [])]
    return await pagina(request, "mant_monitoreos.html", u, c, lista=lista, aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/mantenimiento/monitoreos/{ident}/observacion")
async def monitoreo_obs(request: Request, ident: int, observacion: str = Form(...), c=Depends(conjunto_de),
                        u=Depends(usuario_actual)):
    if not observacion.strip():
        return _volver(request, c, "/monitoreos", "Escribe la observación.")
    m = await row("SELECT id FROM monitoreos WHERE conjunto_id = %s AND id = %s AND activo", (c["id"], ident))
    if not m:
        raise HTTPException(404)
    await row("INSERT INTO bitacora_monitoreo (monitoreo_id, observacion, responsable) VALUES (%s,%s,%s) RETURNING id",
              (ident, observacion.strip()[:1000], u["email"]))
    return _volver(request, c, "/monitoreos", "Observación registrada.")


@router.post("/c/{slug}/mantenimiento/monitoreos/{ident}/cerrar")
async def monitoreo_cerrar(request: Request, ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    r = await row("UPDATE monitoreos SET activo = false WHERE conjunto_id = %s AND id = %s RETURNING id", (c["id"], ident))
    if not r:
        raise HTTPException(404)
    return _volver(request, c, "/monitoreos", "Monitoreo cerrado.")
