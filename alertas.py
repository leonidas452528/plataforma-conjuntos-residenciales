"""Alertas del día para el Resumen: lo que ya pasó de fecha o nadie está atendiendo.

Solo lee; no envía nada. Reglas (cada una es una consulta):
  · PQR sin responsable (las urgentes se destacan) y PQR con el plazo vencido;
  · equipos con mantenimiento vencido y órdenes de servicio pasadas de plazo;
  · rutinas activas que dejaron de ejecutarse (más de un período sin ningún punto cumplido);
  · cartera: la más reciente cargada quedó atrás, y unidades con 3 o más cuotas de administración de deuda.

    python alertas.py     # autoverificación de la regla de rutinas
"""
import asyncio
import logging
from datetime import date, datetime

import formato
from db import row, rows
from mantenimiento import SQL_EQUIPOS
from rutinas import PERIODOS, TZ

log = logging.getLogger("alertas")
CUOTAS_VIEJA = 3  # deuda de 3 o más cuotas de administración


def rutina_atrasada(ultimo: date | None, periodicidad: str, hoy: date) -> bool:
    """Sin ejecutar: nunca se hizo, o ya pasó más de un período completo desde el último punto cumplido."""
    return ultimo is None or (hoy - ultimo).days > PERIODOS[periodicidad]


def _n(n: int, uno: str, varios: str) -> str:
    return f"{n} {uno if n == 1 else varios}"


async def alertas(c) -> list[dict]:
    """[{nivel: 'alta'|'media', texto, enlace}], lo más grave primero. Un fallo aquí no debe tumbar el Resumen."""
    try:
        return await _alertas(c)
    except Exception:
        log.exception("alertas del conjunto %s", c["slug"])
        return []


async def _alertas(c) -> list[dict]:
    cid, base = c["id"], f"/c/{c['slug']}"
    hoy = datetime.now(TZ).date()
    pqr, pqr_venc, equipos, ordenes, rutinas, cartera = await asyncio.gather(
        row("""SELECT count(*) AS n, count(*) FILTER (WHERE nivel = 2) AS urgentes FROM pqr
               WHERE conjunto_id = %s AND estado <> 'Resuelta' AND coalesce(responsable, '') = ''""", (cid,)),
        row("""SELECT count(*) AS n FROM pqr
               WHERE conjunto_id = %s AND estado <> 'Resuelta' AND fecha_limite < now()""", (cid,)),
        row(f"SELECT count(*) AS n FROM ({SQL_EQUIPOS}) q WHERE proximo < %s", (cid, hoy)),
        row("""SELECT count(*) AS n FROM ordenes_servicio
               WHERE conjunto_id = %s AND estado IN ('Abierta', 'En ejecución') AND plazo_ejecucion < %s""", (cid, hoy)),
        rows("""SELECT r.nombre, r.periodicidad,
                       (max(e.ts_local) AT TIME ZONE 'America/Bogota')::date AS ultimo
                FROM rutinas r LEFT JOIN ejecucion_rutinas e ON e.rutina_id = r.id AND e.cumplido
                WHERE r.conjunto_id = %s AND r.activa GROUP BY r.id""", (cid,)),
        row("""WITH ult AS (SELECT max(periodo) AS periodo FROM cartera_periodo WHERE conjunto_id = %s)
               SELECT ult.periodo,
                      count(*) FILTER (WHERE c.admon > 0 AND c.saldo >= %s * c.admon) AS viejas
               FROM ult LEFT JOIN cartera_periodo c ON c.conjunto_id = %s AND c.periodo = ult.periodo
               GROUP BY ult.periodo""", (cid, CUOTAS_VIEJA, cid)))

    res = []
    if pqr["n"]:
        urg = f", {_n(pqr['urgentes'], 'urgente', 'urgentes')}" if pqr["urgentes"] else ""
        res.append({"nivel": "alta" if pqr["urgentes"] else "media", "enlace": f"{base}/pqr",
                    "texto": f"{_n(pqr['n'], 'PQR sin responsable', 'PQR sin responsable')}{urg}."})
    if pqr_venc["n"]:
        res.append({"nivel": "alta", "enlace": f"{base}/pqr",
                    "texto": f"{_n(pqr_venc['n'], 'PQR con el plazo de respuesta vencido', 'PQR con el plazo de respuesta vencido')}."})
    if ordenes["n"]:
        res.append({"nivel": "alta", "enlace": f"{base}/mantenimiento/ordenes",
                    "texto": f"{_n(ordenes['n'], 'orden de servicio pasada de plazo', 'órdenes de servicio pasadas de plazo')}."})
    if equipos["n"]:
        res.append({"nivel": "media", "enlace": f"{base}/mantenimiento",
                    "texto": f"{_n(equipos['n'], 'equipo con mantenimiento vencido', 'equipos con mantenimiento vencido')}."})
    atras = [r["nombre"] for r in rutinas if rutina_atrasada(r["ultimo"], r["periodicidad"], hoy)]
    if atras:
        res.append({"nivel": "media", "enlace": f"{base}/rutinas",
                    "texto": f"{_n(len(atras), 'rutina sin ejecutar', 'rutinas sin ejecutar')}: {', '.join(atras[:3])}"
                             f"{'…' if len(atras) > 3 else ''}."})
    per = cartera and cartera["periodo"]
    if per and (hoy.year * 12 + hoy.month) - (per.year * 12 + per.month) >= 2:
        res.append({"nivel": "media", "enlace": f"{base}/cartera/cargar",
                    "texto": f"La cartera más reciente cargada es de {formato.mes(per)}; ya debería haber una más nueva."})
    if per and cartera["viejas"]:
        res.append({"nivel": "media", "enlace": f"{base}/cartera?estado=mora",
                    "texto": f"{_n(cartera['viejas'], 'unidad debe', 'unidades deben')} {CUOTAS_VIEJA} o más cuotas de administración."})
    return sorted(res, key=lambda a: a["nivel"] != "alta")


if __name__ == "__main__":
    h = date(2026, 10, 12)
    assert rutina_atrasada(None, "Diaria", h)
    assert not rutina_atrasada(date(2026, 10, 12), "Diaria", h)
    assert not rutina_atrasada(date(2026, 10, 11), "Diaria", h)      # ayer: aún no se pasó un período
    assert rutina_atrasada(date(2026, 10, 10), "Diaria", h)          # antier: ayer no se hizo nada
    assert not rutina_atrasada(date(2026, 10, 5), "Semanal", h)
    assert rutina_atrasada(date(2026, 10, 4), "Semanal", h)
    assert rutina_atrasada(date(2026, 9, 11), "Mensual", h)
    print("ok")
