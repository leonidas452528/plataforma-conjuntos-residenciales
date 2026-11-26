"""Control de rutinas (proceso 10): catálogo, ejecución por punto de control (también sin conexión) y tablero
de cumplimiento diario, semanal y mensual.

· La ubicación es el punto de control elegido de una lista, no el GPS (que no distingue piso).
· Cada ejecución guarda ts_local (cuándo pasó, según el dispositivo) y ts_sync (cuándo llegó). Los informes usan ts_local.
· El dispositivo genera un uuid por ejecución: reenviar la cola dos veces no duplica nada.
"""
import asyncio
import base64
import json
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from comun import RAIZ, conjunto_de, conjunto_operativo, pagina, usuario_actual
from db import row, rows
from portal import _servir

router = APIRouter()
UPLOADS = RAIZ / "uploads"
TZ = ZoneInfo("America/Bogota")
SECTORES = ["Limpieza", "Seguridad", "Mantenimiento"]
PERIODOS = {"Diaria": 1, "Semanal": 7, "Mensual": 30}
MAX_CUERPO = 8 * 1024 * 1024


def _puntos(texto: str) -> list[str]:
    vistos = dict.fromkeys(p.strip()[:80] for p in re.split(r"[\n;]", texto or "") if p.strip())
    return list(vistos)[:60]


def _volver(request, c, ruta, texto):
    request.session["aviso"] = texto
    return RedirectResponse(f"/c/{c['slug']}/rutinas{ruta}", 303)


def cumplimiento(rutinas: list[dict], ejecuciones: list[dict], hoy: date) -> dict:
    """% de puntos cumplidos sobre los esperados, para hoy, 7 y 30 días.
    Esperado = puntos × períodos completos de la rutina dentro de la ventana; se cuenta un cumplimiento por punto y período."""
    res = {}
    for nombre, dias in (("hoy", 1), ("semana", 7), ("mes", 30)):
        hechos = esperados = 0
        for r in rutinas:
            p = PERIODOS[r["periodicidad"]]
            periodos = dias // p
            if periodos < 1:
                continue
            esperados += len(r["puntos"]) * periodos
            vistos = set()
            for e in ejecuciones:
                if e["rutina_id"] != r["id"] or not e["cumplido"]:
                    continue
                antig = (hoy - e["dia"]).days
                if 0 <= antig < dias:
                    vistos.add((e["punto"], antig // p))
            hechos += len({v for v in vistos if v[0] in r["puntos"]})
        res[nombre] = {"hechos": hechos, "esperados": esperados,
                       "pct": round(hechos * 100 / esperados) if esperados else None}
    return res


# =============================== ADMINISTRACIÓN ======================================
@router.get("/c/{slug}/rutinas")
async def tablero(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    hoy = datetime.now(TZ).date()
    rut, ejec = await asyncio.gather(
        rows("SELECT * FROM rutinas WHERE conjunto_id = %s ORDER BY activa DESC, sector, nombre", (c["id"],)),
        rows("""SELECT rutina_id, punto, cumplido, (ts_local AT TIME ZONE 'America/Bogota')::date AS dia
                FROM ejecucion_rutinas WHERE conjunto_id = %s AND ts_local >= now() - interval '31 days'""", (c["id"],)))
    activas = [r for r in rut if r["activa"]]
    total = cumplimiento(activas, ejec, hoy)
    for r in rut:
        r["cumpl"] = cumplimiento([r], ejec, hoy) if r["activa"] else None
        r["hoy_hechos"] = len({e["punto"] for e in ejec if e["rutina_id"] == r["id"] and e["cumplido"] and e["dia"] == hoy})
    return await pagina(request, "rutinas.html", u, c, rutinas=rut, total=total, hoy=hoy,
                        aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/rutinas/nueva")
async def nueva_form(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    return await pagina(request, "rutina_form.html", u, c, f={}, sectores=SECTORES, periodos=list(PERIODOS), error=None)


@router.post("/c/{slug}/rutinas/nueva")
async def nueva_crear(request: Request, nombre: str = Form(...), sector: str = Form(...), periodicidad: str = Form(...),
                      puntos: str = Form(...), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    pts = _puntos(puntos)
    f = dict(nombre=nombre.strip()[:120], sector=sector, periodicidad=periodicidad, puntos=puntos)

    async def error(msg):
        return await pagina(request, "rutina_form.html", u, c, f=f, sectores=SECTORES, periodos=list(PERIODOS), error=msg)
    if not f["nombre"] or sector not in SECTORES or periodicidad not in PERIODOS:
        return await error("Escribe el nombre y elige el sector y la periodicidad.")
    if not pts:
        return await error("Agrega al menos un punto de control, uno por línea.")
    n = await row("SELECT count(*) + 1 AS n FROM rutinas WHERE conjunto_id = %s", (c["id"],))
    codigo = f"RUT-{sector[:3].upper()}-{n['n']:02d}"
    while await row("SELECT 1 FROM rutinas WHERE conjunto_id = %s AND codigo = %s", (c["id"], codigo)):
        codigo += "X"
    await row("""INSERT INTO rutinas (conjunto_id, codigo, nombre, sector, periodicidad, puntos) VALUES (%s,%s,%s,%s,%s,%s)
                 RETURNING id""", (c["id"], codigo, f["nombre"], sector, periodicidad, json.dumps(pts, ensure_ascii=False)))
    return _volver(request, c, "", f"Rutina creada con {len(pts)} puntos de control.")


# --- las rutas fijas van antes de /rutinas/{codigo} ---
@router.get("/c/{slug}/rutinas/ejecutar")
async def ejecutar_lista(request: Request, c=Depends(conjunto_operativo), u=Depends(usuario_actual)):
    hoy = datetime.now(TZ).date()
    rut, ejec = await asyncio.gather(
        rows("SELECT id, codigo, nombre, sector, periodicidad, puntos FROM rutinas WHERE conjunto_id = %s AND activa "
             "ORDER BY sector, nombre", (c["id"],)),
        rows("""SELECT rutina_id, punto FROM ejecucion_rutinas WHERE conjunto_id = %s AND cumplido
                AND (ts_local AT TIME ZONE 'America/Bogota')::date = %s""", (c["id"], hoy)))
    for r in rut:
        r["hoy"] = len({e["punto"] for e in ejec if e["rutina_id"] == r["id"]})
    return await pagina(request, "rutinas_ejecutar.html", u, c, rutinas=rut, hoy=hoy)


@router.get("/c/{slug}/rutinas/ejecutar/{codigo}")
async def ejecutar(request: Request, codigo: str, c=Depends(conjunto_operativo), u=Depends(usuario_actual)):
    r = await row("SELECT id, codigo, nombre, sector, periodicidad, puntos FROM rutinas WHERE conjunto_id = %s AND codigo = %s AND activa",
                  (c["id"], codigo))
    if not r:
        raise HTTPException(404)
    hoy = datetime.now(TZ).date()
    hechos = await rows("""SELECT DISTINCT punto FROM ejecucion_rutinas WHERE rutina_id = %s AND cumplido
                           AND (ts_local AT TIME ZONE 'America/Bogota')::date = %s""", (r["id"], hoy))
    datos = {"slug": c["slug"], "rutina": r["codigo"], "puntos": r["puntos"], "hechos": [h["punto"] for h in hechos]}
    return await pagina(request, "rutina_ejecutar.html", u, c, r=r, datos=datos)


@router.post("/c/{slug}/rutinas/sync")
async def sync(request: Request, c=Depends(conjunto_operativo), u=Depends(usuario_actual)):
    """Recibe la cola del dispositivo. Responde qué uuid quedaron guardados para que el cliente los saque de la cola."""
    if "application/json" not in request.headers.get("content-type", ""):
        raise HTTPException(415)
    if int(request.headers.get("content-length") or 0) > MAX_CUERPO:
        raise HTTPException(413)
    try:
        items = (await request.json())["items"]
        if not isinstance(items, list) or len(items) > 100:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400)
    rutinas = {r["codigo"]: r for r in await rows(
        "SELECT id, codigo, puntos FROM rutinas WHERE conjunto_id = %s AND activa", (c["id"],))}
    ahora = datetime.now(timezone.utc)
    guardados, rechazados = [], []
    for it in items:
        uid = str(it.get("uuid", ""))[:64] if isinstance(it, dict) else ""
        try:
            r = rutinas[it["rutina"]]
            punto = str(it["punto"])
            if not uid or punto not in r["puntos"]:
                raise ValueError
            ts = datetime.fromisoformat(str(it["ts_local"]).replace("Z", "+00:00"))
            if ts.tzinfo is None or ts > ahora + timedelta(minutes=10) or ts < ahora - timedelta(days=45):
                raise ValueError
            foto = None
            m = re.fullmatch(r"data:image/jpeg;base64,([A-Za-z0-9+/=]+)", it.get("foto") or "")
            if m:
                raw = base64.b64decode(m.group(1))
                if raw.startswith(b"\xff\xd8\xff") and len(raw) <= 450_000:
                    carpeta = UPLOADS / c["slug"]
                    carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
                    foto = f"rut-{secrets.token_hex(12)}.jpg"
                    (carpeta / foto).write_bytes(raw)
            await row(
                """INSERT INTO ejecucion_rutinas (conjunto_id, rutina_id, punto, operario, ts_local, foto, observaciones, cumplido, uuid)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (conjunto_id, uuid) DO NOTHING RETURNING id""",
                (c["id"], r["id"], punto, u["nombre"], ts, foto, str(it.get("observaciones") or "").strip()[:500] or None,
                 bool(it.get("cumplido")), uid))
            guardados.append(uid)  # incluye los que ya estaban: el cliente igual debe sacarlos de la cola
        except (KeyError, ValueError, TypeError):
            rechazados.append(uid)
    return JSONResponse({"guardados": guardados, "rechazados": rechazados})


@router.get("/c/{slug}/rutinas/foto/{ident}")
async def foto(ident: int, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    r = await row("SELECT foto FROM ejecucion_rutinas WHERE conjunto_id = %s AND id = %s", (c["id"], ident))
    if not r or not r["foto"]:
        raise HTTPException(404)
    return _servir(c["slug"], r["foto"], "image/jpeg")


@router.get("/c/{slug}/rutinas/{codigo}")
async def detalle(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    r = await row("SELECT * FROM rutinas WHERE conjunto_id = %s AND codigo = %s", (c["id"], codigo))
    if not r:
        raise HTTPException(404)
    lista = await rows("""SELECT id, punto, operario, ts_local, ts_sync, cumplido, observaciones, foto
                          FROM ejecucion_rutinas WHERE rutina_id = %s ORDER BY ts_local DESC LIMIT 100""", (r["id"],))
    hoy = datetime.now(TZ).date()
    ejec = [{"rutina_id": r["id"], "punto": e["punto"], "cumplido": e["cumplido"], "dia": e["ts_local"].astimezone(TZ).date()}
            for e in lista]
    return await pagina(request, "rutina.html", u, c, r=r, lista=lista, cumpl=cumplimiento([r], ejec, hoy) if r["activa"] else None,
                        aviso=request.session.pop("aviso", None))


@router.post("/c/{slug}/rutinas/{codigo}/estado")
async def cambiar(request: Request, codigo: str, accion: str = Form(...), c=Depends(conjunto_de), u=Depends(usuario_actual)):
    r = await row("UPDATE rutinas SET activa = %s WHERE conjunto_id = %s AND codigo = %s RETURNING nombre",
                  (accion == "activar", c["id"], codigo))
    if not r:
        raise HTTPException(404)
    return _volver(request, c, f"/{codigo}", "Rutina activada." if accion == "activar" else "Rutina desactivada: ya no aparece para los operarios.")
