"""Genera la guía en PDF para la administradora (reportlab, sin otras dependencias).

    python3 docs/generar_guia.py        # escribe docs/Guia_administradora_Azalea.pdf
"""
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

F = "/usr/share/fonts/truetype/dejavu/"
pdfmetrics.registerFont(TTFont("D", F + "DejaVuSans.ttf"))
pdfmetrics.registerFont(TTFont("DB", F + "DejaVuSans-Bold.ttf"))
pdfmetrics.registerFont(TTFont("DI", F + "DejaVuSans-Oblique.ttf"))
pdfmetrics.registerFontFamily("D", normal="D", bold="DB", italic="DI", boldItalic="DB")

TINTA, VERDE, GRIS, AVISO = colors.HexColor("#17241f"), colors.HexColor("#1f3b2d"), colors.HexColor("#f1f3f1"), colors.HexColor("#fff4d6")
base = ParagraphStyle("b", fontName="D", fontSize=10.5, leading=15, textColor=TINTA, spaceAfter=5)
peq = ParagraphStyle("p", parent=base, fontSize=9, leading=12.5, spaceAfter=0)
h1 = ParagraphStyle("h1", parent=base, fontName="DB", fontSize=16, leading=20, textColor=VERDE, spaceBefore=6, spaceAfter=8)
h2 = ParagraphStyle("h2", parent=base, fontName="DB", fontSize=12, leading=16, textColor=VERDE, spaceBefore=10, spaceAfter=5)
tit = ParagraphStyle("t", parent=base, fontName="DB", fontSize=22, leading=27, textColor=VERDE, alignment=TA_CENTER, spaceAfter=6)
sub = ParagraphStyle("s", parent=base, fontSize=12, leading=17, alignment=TA_CENTER)
paso = ParagraphStyle("paso", parent=base, leftIndent=0.9 * cm, firstLineIndent=-0.9 * cm, spaceAfter=7)

URL = "https://tu-dominio.ejemplo"


def p(t, s=base):
    return Paragraph(t, s)


def pasos(items, ini=1):
    return [p(f"<b>{i}.</b>&nbsp; {t}", paso) for i, t in enumerate(items, ini)]


def caja(texto, color=AVISO):
    t = Table([[p(texto, base)]], colWidths=[17 * cm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), color), ("BOX", (0, 0), (-1, -1), 0.6, VERDE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return t


def tabla(filas, anchos, cab):
    datos = [[p(f"<b>{c}</b>", peq) for c in cab]] + [[p(c, peq) for c in f] for f in filas]
    t = Table(datos, colWidths=anchos, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), GRIS), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b9c4bd")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return t


def pie(c, doc):
    c.saveState()
    c.setFont("D", 8)
    c.setFillColor(colors.HexColor("#666666"))
    c.drawString(2 * cm, 1.2 * cm, "Guía de la administradora · CR Azalea V.I.S.-PH")
    c.drawRightString(letter[0] - 2 * cm, 1.2 * cm, f"Página {doc.page}")
    c.restoreState()


S = []
# --- portada y entrada ---------------------------------------------------------------
S += [Spacer(1, 1.2 * cm), p("Guía paso a paso para la administradora", tit),
      p("Plataforma de administración · CR Azalea V.I.S.-PH", sub), Spacer(1, 0.5 * cm),
      caja("<b>Antes de llamar:</b> busca tu problema en la sección 5 («Si algo no sale», al final). Casi todo tiene respuesta ahí. "
           "Si igual necesitas ayuda, escribe qué estabas haciendo, el mes y la hora, y adjunta una captura de pantalla."),
      Spacer(1, 0.3 * cm), p("1. Cómo entrar", h1)]
S += pasos([
    f"Abre el navegador (Chrome) y escribe la dirección de la plataforma: <b>{URL}</b>",
    "Aparece primero una ventanita que pide <b>usuario y clave de acceso</b> (es la «puerta»). Escríbelos tal como te los entregaron. "
    "Usuario: ____________________ &nbsp; Clave: ____________________ (anótalos a mano; no están en este documento).",
    "Luego aparece la pantalla <b>Administración de conjuntos</b>: escribe tu <b>correo</b> y tu <b>contraseña</b> y pulsa <b>Ingresar</b>.",
    "Entras al <b>Resumen</b> de Azalea. En la barra de la izquierda están todas las secciones.",
])
S.append(caja("Nunca compartas la clave de la puerta ni tu contraseña, ni las pegues en correos o chats. Si sospechas que otra persona "
              "las conoce, avisa para cambiarlas."))

# --- diario ----------------------------------------------------------------------------
S += [p("2. Cada día (5 minutos)", h1),
      p("Al entrar, mira la lista de avisos que está arriba en el <b>Resumen</b>. Cada línea es un enlace: "
        "pulsa y te lleva a donde se resuelve. Si dice <i>«Nada vencido ni sin atender»</i>, no hay nada que hacer.")]
S.append(tabla([
    ["PQR sin responsable", "Entra a <b>Quejas y PQR</b>, abre la PQR, escribe quién la atiende en <b>Responsable</b> y pulsa <b>Guardar cambios</b>."],
    ["PQR con el plazo de respuesta vencido", "Respóndela hoy: abre la PQR, escribe en <b>Respuesta dada</b>, cambia el <b>Estado</b> a «En gestión» o «Resuelta» y guarda."],
    ["Orden de servicio pasada de plazo", "<b>Mantenimiento</b> → órdenes. Llama al proveedor, anota la fecha en que lo hará o ciérrala si ya se hizo."],
    ["Equipo con mantenimiento vencido", "<b>Mantenimiento</b>: programa el servicio y, cuando se haga, regístralo en la bitácora del equipo."],
    ["Rutina sin ejecutar", "El operario debe hacerla en <b>Rutinas de hoy</b> (desde el celular). Si no la hizo, pregúntale; no la marques por él."],
    ["La cartera más reciente es de [mes]", "Falta cargar la cartera del mes. Ve a la sección 3."],
    ["Unidades que deben 3 o más cuotas", "Revísalas en <b>Cartera → Saldos</b> (filtro «en mora») y llévalas al consejo."],
], [5.2 * cm, 11.8 * cm], ["Si dice…", "Haz esto"]))
S.append(Spacer(1, 4))
S.append(p("Las PQR urgentes (hurto, incendio, fuga de gas, agresión…) salen marcadas. Esas se atienden primero y siempre con un responsable."))

# --- mensual: cartera -------------------------------------------------------------------
S += [PageBreak(), p("3. Cada mes: cargar la cartera", h1),
      p("Esto se hace <b>una vez al mes</b>, apenas la contadora entregue el cierre. Tarda unos 10 minutos.")]
S.append(p("A. Prepara el archivo", h2))
S += pasos([
    "Opción 1 (recomendada): usa la <b>Plantilla_cartera_mensual.xlsx</b>. Ya trae los 280 apartamentos; solo llenas los valores "
    "del mes. Sigue las instrucciones de su segunda hoja.",
    "Opción 2: sube tal cual el libro de la contadora. La plataforma busca sola la hoja <b>«Saldos Cartera a Publicar»</b>. "
    "No cambies nombres de hojas ni de columnas.",
    "Guarda siempre como <b>Libro de Excel (.xlsx)</b>. Máximo 10 MB.",
])
S.append(p("B. Súbelo", h2))
S += pasos([
    "En la barra de la izquierda pulsa <b>Cartera</b>, y arriba la pestaña <b>Cargar Excel</b>.",
    "Pulsa <b>Archivo de Excel</b> y escoge el archivo.",
    "En <b>Mes de la cartera</b> elige el mes al que corresponden los saldos (no el mes en que lo estás subiendo). "
    "Ejemplo: saldos de octubre → octubre 2026.",
    "Pulsa <b>Revisar archivo</b>. <b>Todavía no se ha cambiado nada:</b> es solo una vista previa.",
])
S.append(p("C. Revisa la vista previa (lo más importante)", h2))
S.append(p("Arriba hay un cuadro con números. Debes ver que <b>«Se aplicarán»</b> sea 280 y <b>«No se aplicarán»</b> sea 0. "
           "Luego mira las tablas de abajo:"))
S.append(tabla([
    ["Hoja usada", "Debe ser la de cartera («Saldos Cartera a Publicar» o «Cartera»). Si no, cámbiala en la lista que aparece."],
    ["Mes distinto", "Si dice «El archivo parece ser de otro mes»: pulsa <b>Descartar</b> y vuelve a subirlo con el mes correcto."],
    ["Filas que no se aplicarán", "Hay un error en esa fila (apartamento que no existe, repetido o sin saldo). <b>Corrígelo en el Excel y vuelve a subir.</b> "
                                 "Mientras tanto, esa fila no cambia."],
    ["Avisos: propietario distinto", "El nombre del archivo no coincide con el registrado. El saldo sí se aplica. Solo anótalo; si de verdad cambió el propietario, actualiza el registro."],
    ["Avisos: saldo calculado / no cuadra", "El saldo venía vacío o no suma sus conceptos. Se aplica igual; revisa esa fila con la contadora."],
    ["No vienen en el archivo", "Esos apartamentos no cambian. Si faltan muchos, el archivo está incompleto."],
], [4.6 * cm, 12.4 * cm], ["Qué ves", "Qué significa y qué hacer"]))
S.append(Spacer(1, 6))
S.append(caja("<b>No pulses Aplicar si:</b> «Se aplicarán» no es 280, aparece «No se aplicarán» con filas, la hoja no es la de cartera "
              "o el mes está mal. Corrige y vuelve a subir. Subir de nuevo es seguro: reemplaza los saldos del mes, no duplica."))
S.append(p("D. Aplica y comprueba", h2))
S += pasos([
    "Pulsa <b>Aplicar 280 apartamentos</b> y confirma. Es todo o nada: o se guardan todos o ninguno.",
    "Ve al <b>Resumen</b> y verifica que arriba diga «Cartera de [el mes]». Comprueba: <i>por cobrar − a favor por anticipos = total del archivo</i> "
    "(la fila TOTAL del Excel).",
    "Si te equivocaste después de aplicar: corrige el Excel y súbelo otra vez con el <b>mismo mes</b>. Se reemplazan los saldos.",
    "Si durante el mes entran pagos, puedes volver a cargar el archivo actualizado del mismo mes cuando quieras.",
])

# --- otras tareas ----------------------------------------------------------------------
S += [PageBreak(), p("4. Otras tareas del mes", h1)]
S.append(tabla([
    ["Informe para la cartelera", "<b>Cartera → Informe para cartelera</b>. Genera el resumen sin nombres para publicar. "
                                  "El listado por apartamento solo debe publicarse con confirmación del consejo."],
    ["Análisis", "<b>Cartera → Análisis</b>: compara este mes con el anterior, por torre y por rango de deuda. Sirve para el informe al consejo."],
    ["Comunicados", "<b>Comunicados</b>: redacta, elige a quién va (todos, una torre o un apartamento) y publica. Aparece en el portal del residente."],
    ["Mantenimiento y rutinas", "Revisa el panel de <b>Mantenimiento</b> (equipos próximos a vencer) y el tablero de <b>Rutinas</b> (cumplimiento)."],
    ["Cartas de cobro", "<b>Cartas de cobro</b> está en <b>modo prueba</b>: los correos no llegan a los propietarios, llegan a un correo de pruebas. "
                        "<b>No cambies eso ni envíes cobros reales</b> hasta que lo autorice el consejo y se active el envío."],
    ["Registro de residentes", "Sigue bloqueado hasta que se publique la política de tratamiento de datos. No registres personas todavía."],
], [4.6 * cm, 12.4 * cm], ["Tarea", "Cómo"]))
S.append(Spacer(1, 8))
S.append(p("Reglas de oro", h2))
S += [p("•&nbsp; Guarda una copia del Excel que subiste (con el mes en el nombre, por ejemplo <i>Cartera_2026-10.xlsx</i>).", base),
      p("•&nbsp; No borres filas, no cambies los títulos de las columnas, no combines celdas.", base),
      p("•&nbsp; Escribe solo números en los valores: sin $, sin letras. El anticipo (saldo a favor) va en negativo.", base),
      p("•&nbsp; La plataforma hace una copia de seguridad cifrada todas las noches. Aun así, no borres archivos de la carpeta de la plataforma.", base),
      p("•&nbsp; Datos de residentes: no los envíes por WhatsApp ni los publiques sin autorización (Ley 1581 de 2012).", base)]

# --- problemas ------------------------------------------------------------------------
S += [PageBreak(), p("5. Si algo no sale", h1)]
S.append(tabla([
    ["No puedo entrar / la página no abre",
     "Revisa que la dirección esté bien escrita y que tengas internet. Si la ventanita de la puerta rechaza la clave, "
     "revísala (mayúsculas y minúsculas). Si la plataforma está apagada (el computador del servicio está apagado), espera y reintenta en unos minutos."],
    ["«Sube el archivo en formato .xlsx»", "Abre el archivo en Excel y guárdalo como <b>Libro de Excel (.xlsx)</b>."],
    ["«El archivo está vacío o pesa más de 10 MB»",
     "Copia solo la hoja de cartera a un libro nuevo, o usa la plantilla. Quita imágenes."],
    ["«No pude abrir el archivo»", "Ábrelo en Excel, guárdalo de nuevo y sube la copia. Si estaba protegido con contraseña, quítala."],
    ["«No encontré una tabla de cartera»", "El archivo debe tener una fila de títulos con <b>APTO</b> y <b>SALDO</b>. Usa la plantilla."],
    ["«Menos del 30 % de sus apartamentos coincide»", "El archivo es de otro conjunto o los números de apartamento están mal escritos (deben ser como 1101, 2305…)."],
    ["«Elige el mes de la cartera»", "Falta el mes en el formulario: selecciónalo y pulsa Revisar archivo otra vez."],
    ["«No hay filas aplicables»", "Todas las filas tienen errores. Revisa «Filas que no se aplicarán» y corrige."],
    ["Apliqué un mes equivocado", "Sube el archivo correcto con el mes correcto; el mes equivocado se puede corregir subiendo de nuevo "
                                  "ese mes. Si no sabes cómo quedó, avisa antes de seguir cargando."],
    ["Los números del Resumen no coinciden con la contabilidad",
     "Por cobrar solo suma saldos positivos; los anticipos van aparte. Resta: por cobrar − a favor = total neto del archivo."],
], [5.4 * cm, 11.6 * cm], ["Qué ves", "Qué hacer"]))
S.append(Spacer(1, 10))
S.append(caja("<b>Si necesitas ayuda:</b> escribe (1) qué estabas haciendo, (2) el mes de la cartera y el nombre del archivo, "
              "(3) el mensaje exacto en pantalla y (4) una captura. Así se resuelve a la primera."))

SalidaPDF = Path(__file__).with_name("Guia_administradora_Azalea.pdf")
doc = SimpleDocTemplate(str(SalidaPDF), pagesize=letter, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm,
                        bottomMargin=2 * cm, title="Guía de la administradora · CR Azalea V.I.S.-PH",
                        author="Plataforma de administración de conjuntos")
doc.build(S, onFirstPage=pie, onLaterPages=pie)
print("escrito", SalidaPDF)
