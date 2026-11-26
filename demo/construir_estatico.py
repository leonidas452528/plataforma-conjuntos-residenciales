"""Congela la plataforma (corriendo contra la BASE DE DEMO) en HTML estático para publicarla en Netlify.

    python demo/construir_estatico.py http://127.0.0.1:8767 demo/dist
Solo lee páginas; no escribe nada en la plataforma salvo generar un código de acceso de la demo.
"""
import http.cookiejar
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BASE, SALIDA = sys.argv[1].rstrip("/"), Path(sys.argv[2])
RAIZ = Path(__file__).resolve().parent.parent
BANDA = ('<p class="aviso demo-banda" role="note"><strong>Demostración con datos ficticios.</strong> '
         'Los nombres, correos y saldos son inventados y las acciones están desactivadas.</p>')


def sesion():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def pedir(op, ruta, datos=None):
    cuerpo = urllib.parse.urlencode(datos).encode() if datos else None
    with op.open(urllib.request.Request(BASE + ruta, data=cuerpo)) as r:
        return r.read().decode()


admin, res = sesion(), sesion()
pedir(admin, "/login", {"email": "demo@ejemplo.test", "clave": "claveDemo-12345"})
html_pqr = pedir(admin, "/c/demo/pqr")
urgente = re.search(r"/c/demo/pqr/(PQR-[\d-]+)\"[^>]*>[^<]*</a></td>\s*<td>Queja", html_pqr)
urgente = urgente.group(1) if urgente else re.findall(r"/c/demo/pqr/(PQR-[\d-]+)", html_pqr)[0]

# código de acceso de una unidad de la demo, para mostrar el portal desde adentro
codigo = re.search(r'<td class="apto">([A-Z0-9]{4}-[A-Z0-9]{4})</td>',
                   pedir(admin, "/c/demo/portal/codigos", {"unidad": "3102"})).group(1)
pedir(res, "/r/demo/ingresar", {"apto": "3102", "codigo": codigo})

# una carga de Excel de ejemplo (desordenada a propósito) para mostrar la vista previa; solo se revisa, no se aplica
import io, random, uuid, zipfile as _z
def _xlsx_demo():
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Cartera a octubre"
    ws.append(["CONJUNTO RESIDENCIAL AZALEA (DEMOSTRACIÓN)"]); ws.append(["Cartera a octubre 2026"])
    ws.append(["Propietario", "Valor adeudado", "Apartamento", "Cédula"])
    import re as _re
    mora = pedir(admin, "/c/demo/cartera?estado=todos")
    filas = _re.findall(r'<td class="apto">(\d{3,5})</td>\s*<td>([^<]+)<small>', mora)[:40]
    r = random.Random(3)
    for cod, nombre in filas:
        ws.append([nombre.strip(), r.choice([0, 302000, 345000, 1200000, 2300000]), cod, ""])
    ws.append(["Torre 9 nueva", 500000, "9999", ""])        # apartamento que no existe
    b = io.BytesIO(); wb.save(b); return b.getvalue()
def _subir(op, ruta, campos, nombre, datos):
    lim = uuid.uuid4().hex
    cuerpo = b""
    for k, v in campos.items():
        cuerpo += f'--{lim}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    cuerpo += (f'--{lim}\r\nContent-Disposition: form-data; name="archivo"; filename="{nombre}"\r\n'
               f'Content-Type: application/octet-stream\r\n\r\n').encode() + datos + f'\r\n--{lim}--\r\n'.encode()
    req = urllib.request.Request(BASE + ruta, data=cuerpo, headers={"Content-Type": f"multipart/form-data; boundary={lim}"})
    with op.open(req) as r_:
        return r_.geturl()
url_carga = _subir(admin, "/c/demo/cartera/cargar", {"mes": "2026-10"}, "cartera_octubre.xlsx", _xlsx_demo())
ruta_carga = urllib.parse.urlparse(url_carga).path

PAGINAS = [  # (url, archivo, sesión)
    ("/c/demo", "index.html", admin),
    ("/c/demo/cartera", "cartera.html", admin),
    ("/c/demo/cartera?estado=mora", "cartera-mora.html", admin),
    ("/c/demo/cartas", "cartas.html", admin),
    ("/c/demo/cartera/analisis", "cartera-analisis.html", admin),
    ("/c/demo/cartera/informe", "cartera-informe.html", admin),
    ("/c/demo/cartera/cargar", "cartera-cargar.html", admin),
    (ruta_carga, "cartera-revision.html", admin),
    ("/c/demo/cartera/informe/ver?periodo=2026-10-01&tipo=resumen", "informe-cartelera.html", admin),
    ("/c/demo/pqr", "pqr.html", admin),
    (f"/c/demo/pqr/{urgente}", "pqr-detalle.html", admin),
    ("/c/demo/comprobantes", "comprobantes.html", admin),
    ("/c/demo/portal", "portal.html", admin),
    ("/r/demo", "residente.html", sesion()),
    ("/r/demo/inicio", "residente-inicio.html", res),
    ("/r/demo/mensaje", "residente-mensaje.html", res),
]
MAPA = {u: f for u, f, _ in PAGINAS} | {"/": "index.html", "/c/demo/cartera?estado=todos": "cartera.html"}
MAPA.update({"/c/demo/cartera/informe/ver?periodo=2026-10-01&tipo=resumen": "informe-cartelera.html"})


def reescribir(html: str) -> str:
    html = re.sub(r'<script src="/static/vendor/htmx[^"]*"[^>]*></script>\s*', "", html)

    def enlace(m):
        url = m.group(1).replace("&amp;", "&")
        if url in MAPA:
            return f'href="{MAPA[url]}"'
        if url.startswith(("/static/", "/logo/", "#", "mailto:")):
            return m.group(0)
        return 'href="#"'  # cualquier otro enlace interno o absoluto: la demo no navega ahí
    html = re.sub(r'href="([^"]*)"', enlace, html)
    html = html.replace("<form ", "<form onsubmit=\"alert('Demostración: las acciones están desactivadas.');return false;\" ")
    html = re.sub(r"(<body[^>]*>)", r"\1" + BANDA, html, count=1)
    return html.replace("</head>", '<meta name="robots" content="noindex, nofollow">\n</head>', 1)


if SALIDA.exists():
    shutil.rmtree(SALIDA)
SALIDA.mkdir(parents=True)
for url, archivo, op in PAGINAS:
    (SALIDA / archivo).write_text(reescribir(pedir(op, url)), encoding="utf-8")
    print("  ", archivo)
shutil.copytree(RAIZ / "static", SALIDA / "static", ignore=shutil.ignore_patterns("vendor"))
(SALIDA / "_headers").write_text("/*\n  X-Robots-Tag: noindex, nofollow\n  Referrer-Policy: no-referrer\n")
(SALIDA / "robots.txt").write_text("User-agent: *\nDisallow: /\n")
print("listo:", SALIDA)
