"""Cartas de cobro: llena la plantilla Word del conjunto, la convierte a PDF con LibreOffice
y la envía por correo. Sin base de datos: recibe filas ya leídas y devuelve bytes/resultados.

Portado del programa de escritorio (carta_moroso.py): mismos marcadores {{...}} y misma plantilla,
pero sin depender de Windows ni de Microsoft Word.
"""
import io
import json
import os
import smtplib
import ssl
import subprocess
import tempfile
import threading
from datetime import date
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

import formato

RAIZ = Path(__file__).resolve().parent
CORREO_DIR = Path(os.environ.get("CORREO_DIR", RAIZ / "correo"))
PERFIL_SOFFICE = Path(os.environ.get("SOFFICE_PERFIL", Path.home() / ".cache" / "conjuntos-soffice"))
MARCADORES = ["NOMBRE", "APTO", "IDENTIFICACION", "MONTO_MORA", "FECHA", "NOMBRE_CONJUNTO", "PERIODO"]
_SOFFICE = threading.Lock()  # LibreOffice no admite dos conversiones a la vez con el mismo perfil


class ErrorCarta(Exception):
    """Mensaje pensado para mostrarse tal cual a la administradora."""


# --- plantilla ---------------------------------------------------------------------
def ruta_plantilla(slug: str) -> Path:
    propia = RAIZ / "plantillas" / slug / "carta_moroso.docx"
    return propia if propia.exists() else RAIZ / "plantillas" / "_defecto" / "carta_moroso.docx"


def validar_plantilla(datos: bytes) -> None:
    if len(datos) > 2_000_000:
        raise ErrorCarta("La plantilla pesa más de 2 MB.")
    try:
        docx.Document(io.BytesIO(datos))
    except Exception as e:  # noqa: BLE001  (docx lanza varios tipos según el daño del archivo)
        raise ErrorCarta("El archivo no es un documento de Word (.docx) válido.") from e


def _parrafos(d):
    yield from d.paragraphs
    for t in d.tables:
        for f in t.rows:
            for c in f.cells:
                yield from c.paragraphs
    for s in d.sections:
        yield from s.header.paragraphs
        yield from s.footer.paragraphs


def valores(conjunto: dict, fila: dict, periodo: date) -> dict:
    return {
        "NOMBRE": formato.nombre(fila.get("nombre")),
        "APTO": fila["codigo"],
        "IDENTIFICACION": fila.get("documento") or "",
        "MONTO_MORA": formato.cop(fila["saldo"]),
        "FECHA": date.today().strftime("%d/%m/%Y"),
        "NOMBRE_CONJUNTO": conjunto["nombre"],
        "PERIODO": formato.mes(periodo),
    }


def llenar(ruta: Path, vals: dict, logo: Path | None = None) -> bytes:
    d = docx.Document(ruta)
    for p in _parrafos(d):
        # Word parte el texto en varios "runs" (corrector, formato); se unen y el resultado
        # queda en el primero para conservar su estilo.
        texto = "".join(r.text for r in p.runs)
        if "{{" not in texto:
            continue
        for k, v in vals.items():
            texto = texto.replace("{{%s}}" % k, v)
        p.runs[0].text = texto
        for r in p.runs[1:]:
            r.text = ""
    # la plantilla propia del conjunto manda: el logo solo se agrega si ella no trae ninguna imagen
    if logo and logo.is_file() and not d.inline_shapes and d.paragraphs:
        p = d.paragraphs[0].insert_paragraph_before()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(logo), height=Cm(2.2))
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def a_pdf(docxs: dict[str, bytes]) -> dict[str, bytes]:
    """Convierte varios .docx en una sola corrida de LibreOffice. Las claves deben ser nombres seguros."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for n, datos in docxs.items():
            (tmp / f"{n}.docx").write_bytes(datos)
        PERFIL_SOFFICE.mkdir(parents=True, exist_ok=True)
        cmd = ["soffice", f"-env:UserInstallation={PERFIL_SOFFICE.as_uri()}", "--headless",
               "--convert-to", "pdf", "--outdir", str(tmp), *[str(tmp / f"{n}.docx") for n in docxs]]
        try:
            with _SOFFICE:
                subprocess.run(cmd, check=True, capture_output=True, timeout=180)
            return {n: (tmp / f"{n}.pdf").read_bytes() for n in docxs}
        except FileNotFoundError as e:
            raise ErrorCarta("No se pudo generar el PDF: LibreOffice no está instalado en el servidor.") from e
        except (subprocess.SubprocessError, OSError) as e:
            raise ErrorCarta("No se pudo convertir la carta a PDF. Revisa que la plantilla abra bien en Word.") from e


def listado_docx(nombre_conjunto: str, periodo: date, filas: list[dict]) -> bytes:
    d = docx.Document()
    s = d.sections[0]
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Cm(2.5)
    d.styles["Normal"].font.name = "Calibri"
    d.styles["Normal"].font.size = Pt(11)
    d.add_heading(f"Listado de morosos - {nombre_conjunto}", level=1).alignment = WD_ALIGN_PARAGRAPH.CENTER
    d.add_paragraph(f"Cartera de {formato.mes(periodo)}. Generado el {date.today():%d/%m/%Y}.")
    d.add_paragraph(f"Total de unidades en mora: {len(filas)}")
    t = d.add_table(rows=1, cols=3)
    t.style = "Light Grid Accent 1"
    for c, h in zip(t.rows[0].cells, ("Apto", "Propietario", "Saldo")):
        c.text = h
    for f in filas:
        c = t.add_row().cells
        c[0].text, c[1].text, c[2].text = f["codigo"], formato.nombre(f.get("nombre")), formato.cop(f["saldo"])
        c[2].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    c = t.add_row().cells
    c[0].text, c[1].text = "Total", ""
    c[2].text = formato.cop(sum(f["saldo"] for f in filas))
    c[2].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


# --- cuenta de correo --------------------------------------------------------------
# ponytail: archivo 0600 por conjunto; al alojar en un servidor compartido, pasar a un
# gestor de secretos o a OAuth de Google.
def leer_correo(slug: str) -> dict | None:
    try:
        return json.loads((CORREO_DIR / f"{slug}.json").read_text())
    except (OSError, ValueError):
        return None


def _smtp(cfg: dict):
    host, port = cfg.get("servidor", "smtp.gmail.com"), int(cfg.get("puerto", 465))
    try:
        if cfg.get("ssl", True):
            s = smtplib.SMTP_SSL(host, port, timeout=30, context=ssl.create_default_context())
        else:
            s = smtplib.SMTP(host, port, timeout=30)
        if cfg.get("login", True):
            s.login(cfg["usuario"], cfg["clave_app"])
        return s
    except smtplib.SMTPAuthenticationError as e:
        raise ErrorCarta("Gmail rechazó el correo o la contraseña de aplicación. "
                         "Debe ser una contraseña de aplicación, no la normal.") from e
    except (smtplib.SMTPException, OSError) as e:
        raise ErrorCarta(f"No se pudo conectar con el servidor de correo: {e}") from e


def guardar_correo(slug: str, usuario: str, clave_app: str) -> None:
    cfg = {"usuario": usuario.strip(), "clave_app": clave_app.replace(" ", "")}
    _smtp(cfg).quit()  # prueba real antes de guardar
    CORREO_DIR.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(CORREO_DIR / f"{slug}.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f)


def mensaje(cfg: dict, conjunto: dict, para: str, apto: str, periodo: date, pdf: bytes,
            prueba_de: str | None = None) -> EmailMessage:
    """`prueba_de` != None marca un correo de PRUEBA: indica quién lo habría recibido en producción."""
    m = EmailMessage()
    m["From"] = formataddr((conjunto["nombre"], cfg["usuario"]))
    m["To"] = para
    if conjunto.get("correo_admin"):
        m["Reply-To"] = conjunto["correo_admin"]
    m["Subject"] = (f"[PRUEBA · unidad {apto}] " if prueba_de is not None else "") \
        + f"Aviso de cartera vencida - {conjunto['nombre']}"
    aviso = (f"*** CORREO DE PRUEBA ***\nEn producción este mensaje iría a: {prueba_de or 'sin correo registrado'}.\n"
             "No se envió a ningún propietario.\n\n") if prueba_de is not None else ""
    m.set_content(aviso +
        f"Cordial saludo,\n\nAdjuntamos el aviso de cartera de su unidad {apto} del "
        f"{conjunto['nombre']}, con corte a {formato.mes(periodo)}.\n\n"
        "Si ya realizó el pago, por favor responda a este correo con el soporte para actualizar su estado.\n\n"
        f"Atentamente,\nAdministración - {conjunto['nombre']}\n")
    m.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"carta_{apto}.pdf")
    return m


def enviar_lote(cfg: dict, mensajes: list[EmailMessage]) -> list[str | None]:
    """Una conexión para todo el lote. Devuelve None por cada envío correcto o el motivo del fallo."""
    resultados = []
    with _smtp(cfg) as s:
        for m in mensajes:
            try:
                s.send_message(m)
                resultados.append(None)
            except (smtplib.SMTPException, ValueError) as e:
                resultados.append(str(e)[:200])
    return resultados
