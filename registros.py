"""Registro de propietarios, residentes y aceptación de datos de visitantes.

Reglas portadas de la especificación original (Fuente12):
  · cada actualización es una fila nueva; solo la última por unidad y tipo es "vigente";
  · firma por canvas guardada como PNG; constancia siempre en PDF;
  · correo con enlace "confirmar recepción" que registra la fecha y hora del clic;
  · el propietario que reside encadena el registro de residentes;
  · informes: historial por inmueble, listado para asamblea con coeficiente, listado de visitantes.
La política de datos personales la define y revisa la administración: sin texto adoptado no se registra a nadie.
"""
import asyncio
import base64
import hashlib
import json
import re
import secrets
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formataddr

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import cartas
import constancias
import directorio
from comun import RAIZ, conjunto_de, pagina, usuario_actual
from db import pool, row, rows
from portal import _pag, _servir, residente

router = APIRouter()
UPLOADS = RAIZ / "uploads"
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TIPOS_DOC = ["CC", "CE", "NIT", "PA", "TI", "PEP", "PPT"]
ROLES_VISITANTE = ["Visitante", "Técnico", "Contratista", "Proveedor", "Otro"]
PREFIJO = {"propietario": "PROP", "residente": "RES", "dp": "DP"}

P_PERSONA = ["nombre", "tipo_doc", "identificacion", "correo", "telefono", "direccion", "ciudad", "pais"]
P_PREDIO = ["id", "matricula", "chip"]
P_EMERG = ["nombre", "correo", "movil", "fijo"]
P_ARREND = ["nombre", "telefono", "correo", "direccion"]
P_SERV = ["acueducto_cuenta", "acueducto_medidor", "energia_cuenta", "energia_medidor", "gas_cuenta", "gas_medidor"]
P_VEH = ["tipo", "placa", "marca", "modelo", "color"]
P_ROD = ["tipo", "marca", "modelo", "color"]
P_AUT = ["nombre", "apellidos", "identificacion", "movil", "parentesco"]
P_MASC = ["tipo", "nombre", "raza", "color", "sexo", "edad_meses"]
P_ITT = ["proveedor", "internet", "telefonia", "television"]


class ErrorRegistro(Exception):
    """Mensaje pensado para mostrarse tal cual a quien llena el formulario."""


# --- lectura del formulario ---------------------------------------------------------------
def leer_formulario(form) -> dict:
    """'personas.0.nombre' → {'personas': [{'nombre': ...}]}; 'emergencia.nombre' → {'emergencia': {...}}."""
    out: dict = {}
    for clave, valor in form.multi_items():
        if not isinstance(valor, str) or clave == "firma":
            continue
        partes = clave.split(".")
        v = valor.strip()[:300]
        if len(partes) == 1:
            out[partes[0]] = v
        elif len(partes) == 2 and not partes[1].isdigit():
            out.setdefault(partes[0], {})[partes[1]] = v
        elif len(partes) == 3 and partes[1].isdigit() and int(partes[1]) < 12:
            out.setdefault(partes[0], {}).setdefault(int(partes[1]), {})[partes[2]] = v
    for k, val in list(out.items()):
        if isinstance(val, dict) and val and all(isinstance(i, int) for i in val):
            out[k] = [val[i] for i in sorted(val)]
    return out


def _filas(lista, claves):
    if not isinstance(lista, list):
        return []
    res = []
    for f in lista:
        limpia = {k: (f.get(k) or "").strip() for k in claves}
        if any(limpia.values()):
            res.append(limpia)
    return res


def _objeto(d, claves):
    d = d if isinstance(d, dict) else {}
    return {k: (d.get(k) or "").strip() for k in claves}


def _si(v) -> str:
    return "Sí" if str(v).lower() in ("si", "sí", "true", "1", "on") else "No"


def _persona_ok(p, quien="La persona"):
    if not p["nombre"] or not p["identificacion"]:
        raise ErrorRegistro(f"{quien}: escribe el nombre completo y el número de identificación.")
    if p["tipo_doc"] not in TIPOS_DOC:
        raise ErrorRegistro(f"{quien}: elige el tipo de documento.")
    if p["correo"] and not EMAIL.match(p["correo"]):
        raise ErrorRegistro(f"{quien}: el correo electrónico no es válido.")


def validar(tipo: str, f: dict) -> dict:
    """Devuelve los datos limpios (solo campos conocidos) o lanza ErrorRegistro."""
    if tipo == "propietario":
        personas = _filas(f.get("personas"), P_PERSONA)
        if not personas:
            raise ErrorRegistro("Registra al menos un propietario.")
        for i, p in enumerate(personas, 1):
            _persona_ok(p, f"Propietario {i}")
        if not personas[0]["correo"] or not personas[0]["telefono"]:
            raise ErrorRegistro("El primer propietario necesita correo y teléfono: a ese correo llega la constancia.")
        d = {"personas": personas, "parqueaderos": _filas(f.get("parqueaderos"), P_PREDIO),
             "depositos": _filas(f.get("depositos"), P_PREDIO),
             "apto_matricula": (f.get("apto_matricula") or "").strip(), "apto_chip": (f.get("apto_chip") or "").strip(),
             "reside_en_el_inmueble": _si(f.get("reside")), "emergencia": _objeto(f.get("emergencia"), P_EMERG),
             "se_arrienda": _si(f.get("se_arrienda")), "arrendador": _objeto(f.get("arrendador"), P_ARREND),
             "servicios": _objeto(f.get("servicios"), P_SERV)}
        if d["se_arrienda"] == "Sí" and not (d["arrendador"]["nombre"] and d["arrendador"]["telefono"]):
            raise ErrorRegistro("Si el inmueble se arrienda, escribe el nombre y el teléfono del arrendador o inmobiliaria.")
        return d
    if tipo == "residente":
        personas = _filas(f.get("personas"), P_PERSONA)
        if not personas:
            raise ErrorRegistro("Registra al menos una persona que resida en el inmueble.")
        for i, p in enumerate(personas, 1):
            _persona_ok(p, f"Residente {i}")
        d = {"uso_inmueble": (f.get("uso_inmueble") or "").strip(), "es_propietario": _si(f.get("es_propietario")),
             "fecha_inicio_arriendo": (f.get("fecha_inicio_arriendo") or "").strip(),
             "valor_canon": re.sub(r"\D", "", f.get("valor_canon") or ""),
             "arrendador": _objeto(f.get("arrendador"), P_ARREND), "emergencia": _objeto(f.get("emergencia"), P_EMERG),
             "personas": personas, "vehiculos": _filas(f.get("vehiculos"), P_VEH),
             "rodantes": _filas(f.get("rodantes"), P_ROD), "autorizados": _filas(f.get("autorizados"), P_AUT),
             "mascotas": _filas(f.get("mascotas"), P_MASC), "itt": _filas(f.get("itt"), P_ITT)}
        if not d["uso_inmueble"]:
            raise ErrorRegistro("Indica cómo se usa el inmueble.")
        if not (d["emergencia"]["nombre"] and d["emergencia"]["movil"]):
            raise ErrorRegistro("Escribe el nombre y el celular de un contacto de emergencia.")
        return d
    if tipo == "dp":
        v = _objeto(f.get("visitante"), ["nombre", "tipo_doc", "identificacion", "correo", "movil"])
        _persona_ok(v, "El visitante")
        rol = (f.get("rol") or "").strip()
        if rol not in ROLES_VISITANTE:
            raise ErrorRegistro("Elige el tipo de visita.")
        if _si(f.get("acepta_ingreso")) != "Sí":
            raise ErrorRegistro("El visitante debe aceptar las condiciones de ingreso.")
        return {"tipo_de_visita": rol, "parqueadero_visitante": (f.get("parqueadero") or "").strip(),
                "visitante": v, "vehiculos": _filas(f.get("vehiculos"), P_VEH),
                "rodantes": _filas(f.get("rodantes"), P_ROD), "acepta_condiciones_de_ingreso": "Sí"}
    raise HTTPException(400)


def _firma(data_url: str) -> bytes:
    m = re.fullmatch(r"data:image/png;base64,([A-Za-z0-9+/=]+)", data_url or "")
    if not m:
        raise ErrorRegistro("Falta la firma: dibújala en el recuadro.")
    raw = base64.b64decode(m.group(1))
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > 500_000:
        raise ErrorRegistro("La firma no es válida. Bórrala y vuelve a dibujarla.")
    if len(raw) < 700:  # un recuadro en blanco pesa muy poco
        raise ErrorRegistro("Falta la firma: dibújala en el recuadro.")
    return raw


# --- creación del registro ----------------------------------------------------------------
def _principal(tipo, datos):
    if tipo == "dp":
        v = datos["visitante"]
        return v["nombre"], v["identificacion"], v["correo"]
    p = datos["personas"][0]
    return p["nombre"], p["identificacion"], p["correo"]


async def crear_registro(c, unidad, tipo, datos, firma_png, canal, creado_por, base_url):
    politica = c.get("politica_texto") or ""
    if not politica.strip():
        raise ErrorRegistro("La administración aún no ha publicado la política de tratamiento de datos personales.")
    version = hashlib.sha256(politica.encode()).hexdigest()[:12]
    nombre, documento, correo = _principal(tipo, datos)
    huella = hashlib.sha256(json.dumps(datos, sort_keys=True, ensure_ascii=False).encode() + firma_png).hexdigest()
    ahora = await row("SELECT now() AS t")
    radicado = f"{PREFIJO[tipo]}-{ahora['t'].astimezone():%Y%m%d-%H%M%S}-{ahora['t'].microsecond // 1000:03d}"
    carpeta = UPLOADS / c["slug"]
    carpeta.mkdir(parents=True, exist_ok=True, mode=0o700)
    firma_nombre = f"firma-{secrets.token_hex(12)}.png"
    (carpeta / firma_nombre).write_bytes(firma_png)
    token = secrets.token_urlsafe(24)
    async with pool.connection() as cx:  # una transacción: la anterior deja de ser vigente y entra la nueva
        if tipo != "dp":
            await cx.execute("UPDATE registros SET vigente = false WHERE unidad_id = %s AND tipo = %s AND vigente",
                             (unidad["id"], tipo))
        cur = await cx.execute(
            """INSERT INTO registros (conjunto_id, unidad_id, tipo, radicado, vigente, nombre, documento, correo, datos,
                                      politica_version, huella, firma, canal, creado_por, token)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, creado""",
            (c["id"], unidad["id"], tipo, radicado, tipo != "dp", nombre, documento, correo,
             json.dumps(datos, ensure_ascii=False), version, huella, firma_nombre, canal, creado_por, token))
        r = await cur.fetchone()
    reg = {"id": r["id"], "tipo": tipo, "radicado": radicado, "vigente": tipo != "dp", "nombre": nombre,
           "documento": documento, "correo": correo, "politica_version": version, "huella": huella,
           "creado": r["creado"], "unidad_codigo": unidad["codigo"], "torre": unidad["torre"], "token": token}
    logo = carpeta / c["logo"] if c.get("logo") else None
    try:
        docx_bytes = constancias.construir(c, reg, datos, carpeta / firma_nombre, logo, politica)
        pdf = (await asyncio.to_thread(cartas.a_pdf, {"constancia": docx_bytes}))["constancia"]
        pdf_nombre = f"reg-{secrets.token_hex(12)}.pdf"
        (carpeta / pdf_nombre).write_bytes(pdf)
        await row("UPDATE registros SET pdf = %s WHERE id = %s RETURNING id", (pdf_nombre, reg["id"]))
        reg["pdf"], reg["pdf_bytes"] = pdf_nombre, pdf
    except cartas.ErrorCarta:
        reg["pdf"], reg["pdf_bytes"] = None, None  # el registro ya quedó; el PDF se puede regenerar
    reg["estado_envio"] = await _enviar(c, reg, base_url)
    directorio.sincronizar_en_segundo_plano(c)  # refresca la copia de Drive sin hacer esperar
    return reg


async def _enviar(c, reg, base_url) -> str:
    """Envía la constancia (en modo prueba, solo a la dirección de pruebas). Nunca interrumpe el registro."""
    cfg = cartas.leer_correo(c["slug"])
    prueba = c.get("correo_pruebas")
    destino = prueba or reg["correo"]
    if not cfg or not destino or not reg.get("pdf_bytes"):
        return "Sin enviar"
    m = EmailMessage()
    m["From"] = formataddr((c["nombre"], cfg["usuario"]))
    m["To"] = destino
    if not prueba and c.get("correo_admin") and c["correo_admin"] != destino:
        m["Cc"] = c["correo_admin"]
    if c.get("correo_admin"):
        m["Reply-To"] = c["correo_admin"]
    titulo = constancias.TITULOS[reg["tipo"]]
    m["Subject"] = ("[PRUEBA] " if prueba else "") + f"{titulo}: constancia {reg['radicado']}"
    aviso = (f"*** CORREO DE PRUEBA *** En producción iría a: {reg['correo'] or 'sin correo'}.\n\n" if prueba else "")
    m.set_content(f"{aviso}Cordial saludo,\n\nAdjuntamos la constancia de su registro ({titulo.lower()}) del inmueble "
                  f"{reg['unidad_codigo']} en {c['nombre']}.\n\nPara dejar constancia de que recibió este documento, "
                  f"confirme la recepción en: {base_url}confirmar/{reg['token']}\n\nAtentamente,\n"
                  f"Administración — {c['nombre']}\n")
    m.add_attachment(reg["pdf_bytes"], maintype="application", subtype="pdf", filename=f"{reg['radicado']}.pdf")
    try:
        res = await asyncio.to_thread(cartas.enviar_lote, cfg, [m])
        ok = res[0] is None
    except cartas.ErrorCarta:
        ok = False
    estado = ("Prueba" if prueba else "Enviado") if ok else "Pendiente"
    await row("UPDATE registros SET estado_envio = %s, enviado = CASE WHEN %s THEN now() END WHERE id = %s RETURNING id",
              (estado, ok, reg["id"]))
    return estado


async def _conjunto_completo(slug_o_id):
    return await row("SELECT * FROM conjuntos WHERE " + ("id = %s" if isinstance(slug_o_id, int) else "slug = %s"),
                     (slug_o_id,))


async def _vigente(unidad_id, tipo):
    r = await row("SELECT datos, creado, radicado FROM registros WHERE unidad_id = %s AND tipo = %s AND vigente",
                  (unidad_id, tipo))
    return r


def _base(request) -> str:
    return str(request.base_url)


# ================================= PORTAL DEL RESIDENTE ================================
@router.get("/r/{slug}/registro")
async def r_hub(request: Request, r=Depends(residente)):
    c = await _conjunto_completo(r["cid"])
    prop, res = await asyncio.gather(_vigente(r["unidad_id"], "propietario"), _vigente(r["unidad_id"], "residente"))
    return _pag(request, "portal_registro.html", r, prop=prop, res=res, politica=bool((c["politica_texto"] or "").strip()),
                aviso=request.session.pop("aviso", None))


async def _formulario_portal(request, r, tipo, f=None, error=None):
    c = await _conjunto_completo(r["cid"])
    if not (c["politica_texto"] or "").strip():
        raise HTTPException(409, "La administración aún no ha publicado la política de tratamiento de datos.")
    previo = await _vigente(r["unidad_id"], tipo)
    v = f if f is not None else (previo["datos"] if previo else {})
    return _pag(request, "portal_registro_form.html", r, tipo=tipo, v=v, error=error, politica=c["politica_texto"],
                tipos_doc=TIPOS_DOC, roles=ROLES_VISITANTE, accion=f"/r/{r['slug']}/registro/{tipo}",
                actualiza=bool(previo), unidad={"codigo": r["codigo"]})


@router.get("/r/{slug}/registro/{tipo}")
async def r_form(request: Request, tipo: str, r=Depends(residente)):
    if tipo not in ("propietario", "residente"):
        raise HTTPException(404)
    return await _formulario_portal(request, r, tipo)


@router.post("/r/{slug}/registro/{tipo}")
async def r_enviar(request: Request, tipo: str, r=Depends(residente)):
    if tipo not in ("propietario", "residente"):
        raise HTTPException(404)
    form = await request.form()
    plano = leer_formulario(form)
    try:
        if _si(plano.get("acepta")) != "Sí":
            raise ErrorRegistro("Para registrarte debes aceptar la política de tratamiento de datos personales.")
        datos = validar(tipo, plano)
        png = _firma(form.get("firma"))
        c = await _conjunto_completo(r["cid"])
        unidad = await row("SELECT id, codigo, torre FROM unidades WHERE id = %s", (r["unidad_id"],))
        reg = await crear_registro(c, unidad, tipo, datos, png, "portal", f"residente {r['codigo']}", _base(request))
    except ErrorRegistro as e:
        return await _formulario_portal(request, r, tipo, plano, str(e))
    if tipo == "propietario" and datos["reside_en_el_inmueble"] == "Sí" and not await _vigente(r["unidad_id"], "residente"):
        request.session["aviso"] = "Registro de propietario guardado. Como resides en el inmueble, completa ahora el registro de residentes."
        return RedirectResponse(f"/r/{r['slug']}/registro/residente", 303)
    request.session["aviso"] = f"Registro guardado. Número de radicado: {reg['radicado']}."
    return RedirectResponse(f"/r/{r['slug']}/registro", 303)


@router.get("/r/{slug}/registro-pdf/{radicado}")
async def r_pdf(radicado: str, r=Depends(residente)):
    k = await row("SELECT pdf FROM registros WHERE unidad_id = %s AND radicado = %s", (r["unidad_id"], radicado))
    if not k or not k["pdf"]:
        raise HTTPException(404)
    return _servir(r["slug"], k["pdf"], "application/pdf")


# =============================== CONFIRMAR RECEPCIÓN ===================================
@router.get("/confirmar/{token}", response_class=HTMLResponse)
async def confirmar(token: str):
    k = await row("""UPDATE registros SET confirmado = coalesce(confirmado, now())
                     WHERE token = %s RETURNING radicado, confirmado""", (token,))
    if not k:
        raise HTTPException(404)
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Recepción confirmada</title><body style='font-family:system-ui;max-width:34rem;margin:15vh auto;padding:0 1rem'>"
        f"<h1>Gracias</h1><p>Registramos la confirmación de recepción del documento <strong>{k['radicado']}</strong> "
        f"el {k['confirmado'].astimezone():%d/%m/%Y a las %H:%M}.</p></body>")


# ================================= ADMINISTRACIÓN ======================================
@router.get("/c/{slug}/registros")
async def a_panel(request: Request, tipo: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    tipo = tipo if tipo in ("propietario", "residente", "dp") else ""
    filtro, p = ("AND r.tipo = %s", [c["id"], tipo]) if tipo else ("", [c["id"]])
    kpi, torres, lista = await asyncio.gather(
        row("""SELECT (SELECT count(*) FROM unidades WHERE conjunto_id = %s) AS unidades,
                      count(*) FILTER (WHERE tipo = 'propietario' AND vigente) AS propietarios,
                      count(*) FILTER (WHERE tipo = 'residente' AND vigente) AS residentes,
                      count(*) FILTER (WHERE tipo = 'dp') AS visitas,
                      count(*) FILTER (WHERE estado_envio = 'Pendiente') AS pendientes,
                      count(*) FILTER (WHERE confirmado IS NULL AND estado_envio IN ('Enviado', 'Prueba')) AS sin_confirmar
               FROM registros WHERE conjunto_id = %s""", (c["id"], c["id"])),
        rows("""SELECT u.torre, count(*) AS unidades,
                       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM registros r WHERE r.unidad_id = u.id
                                                      AND r.tipo = 'propietario' AND r.vigente)) AS con_registro
                FROM unidades u WHERE u.conjunto_id = %s GROUP BY u.torre ORDER BY u.torre""", (c["id"],)),
        rows(f"""SELECT r.radicado, r.tipo, r.vigente, r.nombre, r.canal, r.creado, r.estado_envio, r.confirmado, u.codigo
                 FROM registros r JOIN unidades u ON u.id = r.unidad_id
                 WHERE r.conjunto_id = %s {filtro} ORDER BY r.creado DESC LIMIT 100""", p))
    return await pagina(request, "registros.html", u, c, kpi=kpi, torres=torres, lista=lista, tipo=tipo,
                        politica=bool((c["politica_texto"] or "").strip()), aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/registros/politica")
async def a_politica(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    modelo = constancias.POLITICA_MODELO.format(
        nombre=c["nombre"], nit=f" (NIT {c['nit']})" if c["nit"] else "",
        direccion=c["direccion"] or "[dirección del conjunto]", correo=c["correo_admin"] or "[correo de la administración]")
    return await pagina(request, "registros_politica.html", u, c, modelo=modelo, actual=c["politica_texto"] or "")


@router.post("/c/{slug}/registros/politica")
async def a_politica_guardar(request: Request, texto: str = Form(...), confirmo: str = Form(""),
                             c=Depends(conjunto_de), u=Depends(usuario_actual)):
    texto = texto.strip()[:20000]
    if len(texto) < 200 or confirmo != "si":
        request.session["aviso"] = "Escribe el texto completo y confirma que fue revisado antes de publicarlo."
        return RedirectResponse(f"/c/{c['slug']}/registros/politica", 303)
    await row("UPDATE conjuntos SET politica_texto = %s, politica_actualizada = now() WHERE id = %s RETURNING id",
              (texto, c["id"]))
    request.session["aviso"] = "Política publicada. Desde ahora los registros quedan asociados a esta versión."
    return RedirectResponse(f"/c/{c['slug']}/registros", 303)


async def _unidad(c, codigo):
    return await row("SELECT id, codigo, torre FROM unidades WHERE conjunto_id = %s AND codigo = %s", (c["id"], codigo))


@router.get("/c/{slug}/registros/nuevo")
async def a_nuevo(request: Request, tipo: str = "propietario", unidad: str = "", c=Depends(conjunto_de),
                  u=Depends(usuario_actual)):
    if tipo not in ("propietario", "residente"):
        raise HTTPException(400)
    un = await _unidad(c, unidad.strip()) if unidad.strip() else None
    if not un:
        return await pagina(request, "registros_unidad.html", u, c, tipo=tipo, error=("Ese apartamento no existe." if unidad else None))
    previo = await _vigente(un["id"], tipo)
    return await pagina(request, "registro_form.html", u, c, tipo=tipo, v=(previo["datos"] if previo else {}), error=None,
                        politica=c["politica_texto"] or "", tipos_doc=TIPOS_DOC, roles=ROLES_VISITANTE, unidad=un,
                        accion=f"/c/{c['slug']}/registros/nuevo", actualiza=bool(previo))


@router.post("/c/{slug}/registros/nuevo")
async def a_nuevo_enviar(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    form = await request.form()
    plano = leer_formulario(form)
    tipo, un = plano.get("tipo_registro"), await _unidad(c, (plano.get("unidad") or "").strip())
    if tipo not in ("propietario", "residente", "dp") or not un:
        raise HTTPException(400)
    try:
        if _si(plano.get("acepta")) != "Sí":
            raise ErrorRegistro("La persona debe aceptar la política de tratamiento de datos personales.")
        datos = validar(tipo, plano)
        reg = await crear_registro(c, un, tipo, datos, _firma(form.get("firma")),
                                   "porteria" if tipo == "dp" else "oficina", u["email"], _base(request))
    except ErrorRegistro as e:
        return await pagina(request, "registro_form.html", u, c, tipo=tipo, v=plano, error=str(e),
                            politica=c["politica_texto"] or "", tipos_doc=TIPOS_DOC, roles=ROLES_VISITANTE, unidad=un,
                            accion=f"/c/{c['slug']}/registros/nuevo", actualiza=False)
    request.session["aviso"] = f"Registro guardado: {reg['radicado']}."
    return RedirectResponse(f"/c/{c['slug']}/registros/{reg['radicado']}", 303)


@router.get("/c/{slug}/visitantes/nuevo")
async def a_visitante(request: Request, unidad: str = "", c=Depends(conjunto_de), u=Depends(usuario_actual)):
    un = await _unidad(c, unidad.strip()) if unidad.strip() else None
    if not un:
        return await pagina(request, "registros_unidad.html", u, c, tipo="dp", error=("Ese apartamento no existe." if unidad else None))
    return await pagina(request, "registro_form.html", u, c, tipo="dp", v={}, error=None, politica=c["politica_texto"] or "",
                        tipos_doc=TIPOS_DOC, roles=ROLES_VISITANTE, unidad=un, accion=f"/c/{c['slug']}/registros/nuevo",
                        actualiza=False)


@router.get("/c/{slug}/visitantes")
async def a_visitantes(request: Request, desde: str = "", hasta: str = "", rol: str = "", c=Depends(conjunto_de),
                       u=Depends(usuario_actual)):
    try:
        d0 = date.fromisoformat(desde) if desde else date.today() - timedelta(days=30)
        d1 = date.fromisoformat(hasta) if hasta else date.today()
    except ValueError:
        d0, d1 = date.today() - timedelta(days=30), date.today()
    filtro, p = "", [c["id"], d0, d1 + timedelta(days=1)]
    if rol in ROLES_VISITANTE:
        filtro, p = "AND r.datos->>'tipo_de_visita' = %s", [*p, rol]
    lista = await rows(
        f"""SELECT r.radicado, r.creado, r.datos, u.codigo FROM registros r JOIN unidades u ON u.id = r.unidad_id
            WHERE r.conjunto_id = %s AND r.tipo = 'dp' AND r.creado >= %s AND r.creado < %s {filtro}
            ORDER BY r.creado DESC LIMIT 500""", p)
    return await pagina(request, "visitantes.html", u, c, lista=lista, desde=d0, hasta=d1, rol=rol, roles=ROLES_VISITANTE,
                        generado=date.today())


@router.get("/c/{slug}/registros/asamblea")
async def a_asamblea(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    lista = await rows(
        """SELECT u.codigo, u.torre, u.coeficiente, r.nombre, r.documento, r.creado
           FROM unidades u LEFT JOIN registros r ON r.unidad_id = u.id AND r.tipo = 'propietario' AND r.vigente
           WHERE u.conjunto_id = %s ORDER BY u.torre, u.piso, u.codigo""", (c["id"],))
    from datetime import datetime
    return await pagina(request, "registros_asamblea.html", u, c, lista=lista, generado=datetime.now(),
                        sin_registro=sum(1 for x in lista if not x["nombre"]),
                        con_coef=sum(1 for x in lista if x["coeficiente"] is not None))


@router.get("/c/{slug}/registros/unidad/{codigo}")
async def a_historial(request: Request, codigo: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    un = await _unidad(c, codigo)
    if not un:
        raise HTTPException(404)
    lista = await rows("""SELECT radicado, tipo, vigente, nombre, canal, creado, estado_envio, confirmado
                          FROM registros WHERE unidad_id = %s ORDER BY creado DESC""", (un["id"],))
    return await pagina(request, "registros_historial.html", u, c, un=un, lista=lista)


@router.get("/c/{slug}/registros/{radicado}")
async def a_detalle(request: Request, radicado: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await row("""SELECT r.*, u.codigo AS unidad, u.torre FROM registros r JOIN unidades u ON u.id = r.unidad_id
                     WHERE r.conjunto_id = %s AND r.radicado = %s""", (c["id"], radicado))
    if not k:
        raise HTTPException(404)
    return await pagina(request, "registro_detalle.html", u, c, k=k, secciones=constancias.SECCIONES,
                        rotulos=constancias.ROTULOS, titulos=constancias.TITULOS, aviso=request.session.pop("aviso", None))


@router.get("/c/{slug}/registros/{radicado}/pdf")
async def a_pdf(radicado: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await row("SELECT pdf FROM registros WHERE conjunto_id = %s AND radicado = %s", (c["id"], radicado))
    if not k or not k["pdf"]:
        raise HTTPException(404)
    return _servir(c["slug"], k["pdf"], "application/pdf")


@router.get("/c/{slug}/registros/{radicado}/firma")
async def a_firma(radicado: str, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    k = await row("SELECT firma FROM registros WHERE conjunto_id = %s AND radicado = %s", (c["id"], radicado))
    if not k:
        raise HTTPException(404)
    return _servir(c["slug"], k["firma"], "image/png")


@router.post("/c/{slug}/registros/reintentar")
async def a_reintentar(request: Request, c=Depends(conjunto_de), u=Depends(usuario_actual)):
    pendientes = await rows("""SELECT r.*, un.codigo AS unidad_codigo, un.torre FROM registros r
                               JOIN unidades un ON un.id = r.unidad_id
                               WHERE r.conjunto_id = %s AND r.estado_envio = 'Pendiente' AND r.pdf IS NOT NULL""", (c["id"],))
    ok = 0
    for r in pendientes:
        r["unidad_codigo"], r["pdf_bytes"] = r["unidad_codigo"], (UPLOADS / c["slug"] / r["pdf"]).read_bytes()
        ok += (await _enviar(c, r, _base(request))) in ("Enviado", "Prueba")
    request.session["aviso"] = f"Reintento terminado: {ok} de {len(pendientes)} envíos pendientes salieron."
    return RedirectResponse(f"/c/{c['slug']}/registros", 303)
