"""Piezas compartidas por la administración (app.py) y el portal del residente (portal.py)."""
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

import formato
import urgencia
from db import row, rows

RAIZ = Path(__file__).resolve().parent
plantillas = Jinja2Templates(directory=RAIZ / "templates")


plantillas.env.filters["cop"] = formato.cop
plantillas.env.filters["mes"] = formato.mes
plantillas.env.filters["nombre"] = formato.nombre


# --- sesión y acceso ---------------------------------------------------------------
async def usuario_actual(request: Request):
    uid = request.session.get("uid")
    u = uid and await row(
        "SELECT id, email, nombre, rol FROM usuarios WHERE id = %s AND activo", (uid,))
    if not u:
        raise HTTPException(303, headers={"Location": "/login"})
    return u


async def mis_conjuntos(u):
    return await rows(
        """SELECT c.id, c.slug, c.nombre FROM conjuntos c
           WHERE %s OR EXISTS (SELECT 1 FROM usuario_conjunto uc
                               WHERE uc.conjunto_id = c.id AND uc.usuario_id = %s)
           ORDER BY c.nombre""", (u["rol"] == "super", u["id"]))


async def _conjunto(slug: str, u):
    # 404 y no 403: no revelar qué conjuntos existen
    c = await row(
        """SELECT c.* FROM conjuntos c WHERE c.slug = %s AND
           (%s OR EXISTS (SELECT 1 FROM usuario_conjunto uc
                          WHERE uc.conjunto_id = c.id AND uc.usuario_id = %s))""",
        (slug, u["rol"] == "super", u["id"]))
    if not c:
        raise HTTPException(404)
    return c


async def conjunto_de(slug: str, u=Depends(usuario_actual)):
    """Administración: un operario (aseo, vigilancia) no entra aquí."""
    if u["rol"] == "operario":
        raise HTTPException(404)
    return await _conjunto(slug, u)


async def conjunto_operativo(slug: str, u=Depends(usuario_actual)):
    """Lo que también puede hacer un operario: ejecutar rutinas."""
    return await _conjunto(slug, u)


async def pagina(request, nombre, u, c=None, **ctx):
    per = ctx.get("periodo")
    if per:  # meses entre la cartera cargada y hoy; la plantilla avisa desde 2
        ctx["atraso"] = (date.today().year - per.year) * 12 + date.today().month - per.month
    return plantillas.TemplateResponse(request, nombre, {
        "u": u, "c": c, "conjuntos": await mis_conjuntos(u), **ctx})


async def elegir_periodo(c, pedido):
    ps = [r["periodo"] for r in await rows(
        "SELECT DISTINCT periodo FROM cartera_periodo WHERE conjunto_id = %s ORDER BY periodo DESC", (c["id"],))]
    try:
        p = date.fromisoformat(pedido) if pedido else None
    except ValueError:
        p = None
    return (p if p in ps else (ps[0] if ps else None)), ps


# --- freno contra fuerza bruta (en memoria; con varios procesos habría que moverlo a la base) ---
INTENTOS: dict[str, list[float]] = {}


def bloqueado(clave: str) -> bool:
    ahora = time.time()
    INTENTOS[clave] = [t for t in INTENTOS.get(clave, []) if ahora - t < 300]
    return len(INTENTOS[clave]) >= 5


def fallo(clave: str) -> None:
    INTENTOS.setdefault(clave, []).append(time.time())


# --- PQR: una sola forma de crearlas, venga de la oficina o del portal ------------------
TIPOS_PQR = ["Petición", "Queja", "Reclamo", "Sugerencia", "Felicitación"]
DIAS_ANS = {"Petición": 15, "Queja": 10, "Reclamo": 15, "Sugerencia": 20, "Felicitación": 5}  # Config_PQR del Sheet
PRIORIDAD_POR_NIVEL = {2: "Muy Alta", 1: "Alta", 0: "Media"}


async def crear_pqr(c, unidad_id, tipo, canal, solicitante, asunto, descripcion, adjunto=None, adjunto_mime=None):
    """Registra la PQR con radicado, plazo según el tipo y urgencia calculada por el texto."""
    nivel, motivo = urgencia.evaluar(asunto, descripcion)
    ahora = datetime.now(timezone.utc)
    radicado = f"PQR-{ahora.astimezone():%Y%m%d-%H%M%S}-{ahora.microsecond // 1000:03d}"
    await row(
        """INSERT INTO pqr (conjunto_id, unidad_id, radicado, tipo, canal, prioridad, estado, asunto, descripcion,
                            solicitante, creado, fecha_limite, nivel, motivo, adjunto, adjunto_mime)
           VALUES (%s, %s, %s, %s, %s, %s, 'Nuevo', %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (c["id"], unidad_id, radicado, tipo, canal, PRIORIDAD_POR_NIVEL[nivel], asunto, descripcion,
         solicitante or None, ahora, ahora + timedelta(days=DIAS_ANS[tipo]), nivel, motivo, adjunto, adjunto_mime))
    return radicado, nivel, motivo


# --- comunicados: a quién le corresponde cada uno ---------------------------------------
ALCANCE_UNIDAD = """(c.alcance = 'todos'
        OR (c.alcance = 'torre' AND c.torre = u.torre)
        OR (c.alcance = 'unidad' AND c.unidad_id = u.id))"""
SQL_VISIBLES = f"""SELECT c.id, c.titulo, c.publicado, c.requiere_acuse, a.fecha AS enterado
    FROM comunicados c
    JOIN unidades u ON u.id = %s AND u.conjunto_id = c.conjunto_id
    LEFT JOIN comunicado_acuses a ON a.comunicado_id = c.id AND a.unidad_id = u.id
    WHERE c.estado = 'Publicado' AND (c.vence IS NULL OR c.vence >= current_date) AND {ALCANCE_UNIDAD}"""


async def comunicados_visibles(unidad_id, limite=20):
    return await rows(SQL_VISIBLES + " ORDER BY c.publicado DESC LIMIT %s", (unidad_id, limite))
