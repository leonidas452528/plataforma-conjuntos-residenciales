"""Base de DEMOSTRACIÓN con datos 100 % ficticios (para mostrar la plataforma sin exponer residentes reales).

    DATABASE_URL=... python demo/generar_demo.py
Nombres, correos y saldos son inventados al azar (semilla fija); los números de apartamento siguen la
estructura de un conjunto de 4 torres para que se vea familiar. No lee ninguna fuente real.
"""
import os
import random
from datetime import date, datetime, timedelta, timezone

import psycopg

NOMBRES = ["Camila", "Andrés", "Valentina", "Santiago", "Daniela", "Julián", "Laura", "Mateo", "Sofía", "Sebastián",
           "Mariana", "Felipe", "Carolina", "Nicolás", "Paula", "Diego", "Juliana", "Esteban", "Natalia", "Cristian",
           "Alejandra", "Mauricio", "Lorena", "Camilo", "Tatiana", "Hernán", "Viviana", "Iván", "Marcela", "Óscar"]
APELLIDOS = ["Rojas", "Medina", "Castaño", "Quintero", "Herrera", "Montoya", "Salazar", "Giraldo", "Paredes", "Ocampo",
             "Cárdenas", "Bedoya", "Valencia", "Escobar", "Londoño", "Arboleda", "Beltrán", "Zapata", "Mejía", "Rendón"]
PERIODO = date(2026, 10, 1)
ANTERIOR = date(2026, 9, 1)


def main():
    rnd = random.Random(20261012)
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        cid = db.execute(
            """INSERT INTO conjuntos (slug, nombre, ciudad, correo_admin, umbral_mora, portal_saldo, correo_pruebas)
               VALUES ('demo', 'Conjunto Residencial Azalea (demostración)', 'Cali', 'administracion@ejemplo.test',
                       1000000, true, 'pruebas@ejemplo.test')
               ON CONFLICT (slug) DO UPDATE SET nombre = EXCLUDED.nombre RETURNING id""").fetchone()[0]
        db.execute("DELETE FROM pqr WHERE conjunto_id = %s", (cid,))  # su vínculo a la unidad es SET NULL
        db.execute("DELETE FROM unidades WHERE conjunto_id = %s", (cid,))  # cascada: personas, cartera, comprobantes, accesos
        unidades = []
        for torre in (1, 2, 3, 4):
            for piso in range(1, 11):
                for a in range(1, (7 if torre in (1, 3) else 9)):
                    unidades.append((torre, piso, a))
        en_mora = set(rnd.sample(range(len(unidades)), 26))
        ids = {}
        for i, (t, p, a) in enumerate(unidades):
            codigo = f"{t}{p}{a:02d}"
            uid = db.execute("INSERT INTO unidades (conjunto_id, codigo, torre, piso, numero) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                             (cid, codigo, str(t), p, f"{p}{a:02d}")).fetchone()[0]
            ids[codigo] = uid
            nombre = f"{rnd.choice(NOMBRES)} {rnd.choice(APELLIDOS)} {rnd.choice(APELLIDOS)}"
            db.execute("""INSERT INTO personas (conjunto_id, unidad_id, rol, principal, nombre, documento, correo)
                          VALUES (%s,%s,'propietario',true,%s,%s,%s)""",
                       (cid, uid, nombre, str(rnd.randint(10_000_000, 99_999_999)),
                        f"propietario.{codigo}@ejemplo.test"))
            mora = i in en_mora
            if mora:
                admon = rnd.choice([1_200_000, 1_950_000, 2_300_000, 3_100_000, 4_400_000, 6_000_000, 11_000_000])
            else:
                admon = rnd.choice([0, 0, 0, 0, 302_000, 302_000, 345_000, 480_000])
            retro = 34_666 if admon else 0
            interes = round(admon * 0.012) if mora else 0
            anticipo = -rnd.choice([150_000, 300_000, 450_000]) if (not admon and rnd.random() < 0.15) else 0
            saldo = admon + retro + interes + anticipo
            db.execute("""INSERT INTO cartera_periodo (conjunto_id, unidad_id, periodo, admon, anticipo, intereses,
                                                       retro, saldo) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                       (cid, uid, PERIODO, admon, anticipo, interes, retro, saldo))
            # corte anterior: algunos acumularon, otros pagaron, unos pocos entraron en mora este mes
            previo = max(saldo - rnd.choice([0, 0, 302_000, 604_000]), 0) if saldo > 0 else saldo
            if not mora and rnd.random() < 0.06:
                previo = rnd.choice([400_000, 650_000])
            db.execute("""INSERT INTO cartera_periodo (conjunto_id, unidad_id, periodo, admon, saldo)
                          VALUES (%s,%s,%s,%s,%s)""", (cid, uid, ANTERIOR, max(previo, 0), previo))
        ahora = datetime.now(timezone.utc)
        # PQR ficticias: una urgente, una "alta", chatbot, una resuelta
        casos = [
            ("Queja", "Correo", "1204", "Reporte de hurto", "Reporte de hurto en el parqueadero: anoche se llevaron una bicicleta.", 2, "hurto", "Nuevo", None, 1),
            ("Reclamo", "Portal", "2305", "Daño en el ascensor", "El ascensor de la torre 2 quedó dañado y se queda entre pisos.", 1, "daño", "En gestión", "Administración", 2),
            ("Petición", "Portal", "3102", "Consulta de horario", "¿Hasta qué hora puedo usar el salón social para un evento?", 0, None, "Nuevo", None, 1),
            ("Petición", "WhatsApp", "4407", "Certificado de paz y salvo", "Solicito el paz y salvo para trámite de arrendamiento.", 0, None, "Resuelta", "Contador", 6),
            ("Sugerencia", "Presencial", "1608", "Iluminación en el sendero", "Sugiero más luminarias en el sendero hacia la torre 1.", 0, None, "Nuevo", None, 3),
        ]
        for tipo, canal, cod, asunto, desc, nivel, motivo, estado, resp, dias in casos:
            creado = ahora - timedelta(days=dias)
            db.execute(
                """INSERT INTO pqr (conjunto_id, unidad_id, radicado, tipo, canal, prioridad, estado, asunto, descripcion,
                                    creado, fecha_limite, nivel, motivo, responsable, respuesta, cerrada)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (cid, ids.get(cod), f"PQR-{creado:%Y%m%d-%H%M%S}-{rnd.randint(100, 999)}", tipo, canal,
                 {2: "Muy Alta", 1: "Alta", 0: "Media"}[nivel], estado, asunto, desc, creado,
                 creado + timedelta(days=10), nivel, motivo, resp,
                 "Se envió el paz y salvo al correo del propietario." if estado == "Resuelta" else None,
                 creado + timedelta(days=1) if estado == "Resuelta" else None))
        for cod, valor, ref in [("1204", 302_000, "TRX88213"), ("2305", 345_000, "TRX88290"), ("3102", 780_000, "TRX88314")]:
            db.execute("""INSERT INTO comprobantes (conjunto_id, unidad_id, valor, fecha_pago, referencia, archivo, tipo_mime)
                          VALUES (%s,%s,%s,%s,%s,'demo.png','image/png')""",
                       (cid, ids[cod], valor, date.today() - timedelta(days=2), ref))
        db.execute("DELETE FROM cartera_historico WHERE conjunto_id = %s", (cid,))
        base = 118_000_000
        for k, mes in enumerate([date(2026, m, 1) for m in range(3, 9)]):  # mar–ago, cifras inventadas
            total = base + rnd.randint(-4_000_000, 6_000_000) + k * 5_500_000
            db.execute("INSERT INTO cartera_historico VALUES (%s,%s,'Total',%s)", (cid, mes, total))
        print("demo lista:", len(unidades), "unidades,", len(en_mora), "en mora")


if __name__ == "__main__":
    main()
