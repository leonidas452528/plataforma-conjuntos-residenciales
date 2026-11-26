"""Constancia en PDF de un registro: se arma como documento Word desde cero y se convierte con LibreOffice
(el mismo mecanismo de las cartas). Lleva los datos, la política aceptada, la firma y una huella de integridad."""
import io
from datetime import datetime
from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

import formato

TITULOS = {"propietario": "Registro de propietario", "residente": "Registro de residentes",
           "dp": "Aceptación de política de tratamiento de datos personales"}
ROTULOS = {  # clave del formulario → texto que ve el lector
    "nombre": "Nombre", "tipo_doc": "Tipo de documento", "identificacion": "Identificación", "correo": "Correo",
    "telefono": "Teléfono", "direccion": "Dirección", "ciudad": "Ciudad", "pais": "País", "id": "ID",
    "matricula": "Matrícula", "chip": "Chip", "movil": "Móvil", "fijo": "Fijo", "tipo": "Tipo", "placa": "Placa",
    "marca": "Marca", "modelo": "Modelo", "color": "Color", "apellidos": "Apellidos", "parentesco": "Parentesco",
    "raza": "Raza", "sexo": "Sexo", "edad_meses": "Edad (meses)", "proveedor": "Proveedor", "internet": "Internet",
    "telefonia": "Telefonía", "television": "Televisión",
}
SECCIONES = {  # clave de lista/objeto → título
    "personas": "Personas", "parqueaderos": "Parqueaderos", "depositos": "Depósitos", "emergencia": "Contacto de emergencia",
    "arrendador": "Arrendador o inmobiliaria", "servicios": "Servicios públicos", "vehiculos": "Vehículos",
    "rodantes": "Bicicletas y otros rodantes", "autorizados": "Personas autorizadas a ingresar", "mascotas": "Mascotas",
    "itt": "Servicios de internet, telefonía y televisión", "visitante": "Visitante",
}


def _texto(v) -> str:
    if v is True:
        return "Sí"
    if v is False:
        return "No"
    return str(v) if v not in (None, "") else "—"


def construir(c: dict, reg: dict, datos: dict, firma: Path, logo: Path | None, politica: str) -> bytes:
    d = docx.Document()
    s = d.sections[0]
    s.left_margin = s.right_margin = Cm(2.2)
    s.top_margin = s.bottom_margin = Cm(2.0)
    d.styles["Normal"].font.name = "Calibri"
    d.styles["Normal"].font.size = Pt(10.5)
    if logo and logo.is_file():
        p = d.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(logo), height=Cm(2.0))
    h = d.add_heading(TITULOS[reg["tipo"]], level=1)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = d.add_paragraph(c["nombre"] + (f" · NIT {c['nit']}" if c.get("nit") else ""))
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    t = d.add_table(rows=0, cols=2)
    t.style = "Light Grid Accent 1"
    for k, v in [("Radicado", reg["radicado"]), ("Inmueble", f"{reg['unidad_codigo']} (torre {reg['torre']})"),
                 ("Fecha del registro", reg["creado"].astimezone().strftime("%d/%m/%Y %H:%M")),
                 ("Vigencia", "Vigente" if reg["vigente"] else ("No aplica" if reg["tipo"] == "dp" else "No vigente")),
                 ("Generado el", datetime.now().strftime("%d/%m/%Y %H:%M"))]:
        c1, c2 = t.add_row().cells
        c1.text, c2.text = k, str(v)

    # campos simples primero, luego listas y objetos
    simples = [(k, v) for k, v in datos.items() if not isinstance(v, (list, dict))]
    if simples:
        d.add_heading("Datos del registro", level=2)
        tt = d.add_table(rows=0, cols=2)
        tt.style = "Light Grid Accent 1"
        for k, v in simples:
            c1, c2 = tt.add_row().cells
            c1.text, c2.text = k.replace("_", " ").capitalize(), _texto(v)
    for clave, valor in datos.items():
        if isinstance(valor, dict) and any(valor.values()):
            d.add_heading(SECCIONES.get(clave, clave.capitalize()), level=2)
            tt = d.add_table(rows=0, cols=2)
            tt.style = "Light Grid Accent 1"
            for k, v in valor.items():
                c1, c2 = tt.add_row().cells
                c1.text, c2.text = ROTULOS.get(k, k.replace("_", " ").capitalize()), _texto(v)
        elif isinstance(valor, list) and valor:
            d.add_heading(SECCIONES.get(clave, clave.capitalize()), level=2)
            cols = list(valor[0].keys())
            if len(cols) > 4:  # muchas columnas no caben en vertical: una ficha por elemento
                for n, fila in enumerate(valor, 1):
                    tt = d.add_table(rows=0, cols=2)
                    tt.style = "Light Grid Accent 1"
                    for k in cols:
                        c1, c2 = tt.add_row().cells
                        c1.text = ROTULOS.get(k, k.replace("_", " ").capitalize()) + (f" ({n})" if k == cols[0] and len(valor) > 1 else "")
                        c2.text = _texto(fila.get(k))
                    d.add_paragraph()
            else:
                tt = d.add_table(rows=1, cols=len(cols))
                tt.style = "Light Grid Accent 1"
                for cell, k in zip(tt.rows[0].cells, cols):
                    cell.text = ROTULOS.get(k, k.replace("_", " ").capitalize())
                for fila in valor:
                    for cell, k in zip(tt.add_row().cells, cols):
                        cell.text = _texto(fila.get(k))

    d.add_heading("Autorización de tratamiento de datos personales", level=2)
    d.add_paragraph(f"La persona que firma declaró haber leído y aceptado la política de tratamiento de datos personales "
                    f"vigente de {c['nombre']} (versión {reg['politica_version']}), cuyo texto se transcribe a continuación.")
    q = d.add_paragraph(politica)
    for r in q.runs:
        r.font.size = Pt(8.5)
    d.add_heading("Firma", level=2)
    d.add_paragraph().add_run().add_picture(str(firma), height=Cm(2.6))
    d.add_paragraph(f"{reg.get('nombre') or ''}" + (f" · {reg['documento']}" if reg.get("documento") else ""))
    f = d.add_paragraph(f"Huella de integridad (SHA-256): {reg['huella']}")
    for r in f.runs:
        r.font.size = Pt(7.5)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


POLITICA_MODELO = """POLÍTICA DE TRATAMIENTO DE DATOS PERSONALES — {nombre}

Responsable del tratamiento: {nombre}{nit}, con domicilio en {direccion}. Contacto para consultas y reclamos: {correo}.

1. Marco normativo. Esta política se adopta en cumplimiento de la Ley 1581 de 2012, el Decreto 1377 de 2013 (compilado en el Decreto 1074 de 2015) y demás normas que los modifiquen o complementen.

2. Datos que se recolectan. Datos de identificación y contacto de propietarios, residentes, personas autorizadas y visitantes; datos del inmueble; vehículos y rodantes; mascotas; contactos de emergencia; y la firma como constancia de la autorización.

3. Finalidades. Administrar el conjunto y la propiedad horizontal; mantener actualizado el registro de propietarios y residentes; convocar a asambleas; comunicar avisos, cobros y novedades; gestionar peticiones, quejas y reclamos; controlar el acceso y la seguridad; y cumplir obligaciones legales.

4. Derechos del titular. Conocer, actualizar y rectificar sus datos; solicitar prueba de la autorización; ser informado del uso que se les ha dado; presentar quejas ante la Superintendencia de Industria y Comercio; revocar la autorización y solicitar la supresión cuando no exista un deber legal o contractual de conservarlos; y acceder gratuitamente a ellos.

5. Datos de niños, niñas y adolescentes y datos sensibles. Su suministro es facultativo. No se tratarán datos de menores salvo los indispensables y con autorización de su representante legal.

6. Transferencias y encargados. Los datos no se venden ni se ceden a terceros, salvo a encargados que presten servicios al conjunto (por ejemplo vigilancia o contabilidad) bajo deber de confidencialidad, o por mandato de autoridad competente.

7. Conservación. Los datos se conservan mientras exista la relación con el conjunto y el tiempo que exijan las normas contables, de propiedad horizontal y de archivo.

8. Autorización. Al firmar, el titular declara que fue informado de lo anterior y autoriza de manera libre, previa, expresa e informada el tratamiento de sus datos personales para las finalidades descritas.
"""
