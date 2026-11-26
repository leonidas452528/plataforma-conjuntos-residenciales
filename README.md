# Plataforma de administración de conjuntos residenciales

Aplicación web **multi-conjunto** (cada conjunto tiene su espacio en `/c/<conjunto>`) para que la administración de una propiedad horizontal gestione cartera, residentes, PQR y comunicados, y para que los residentes tengan su propio portal. Está en uso en un conjunto residencial de Cali.

| Resumen | Cartera |
|---|---|
| ![Resumen](docs/capturas/resumen.png) | ![Cartera](docs/capturas/cartera.png) |
| **Directorio** | **Portal del residente** |
| ![Directorio](docs/capturas/directorio.png) | ![Portal](docs/capturas/portal-residente.png) |

*Capturas con el conjunto de demostración (datos ficticios).*

## Panel de administración (`/c/<conjunto>`)
- **Resumen y alertas:** morosos, PQR abiertas y vencimientos.
- **Cartera:** importación del Excel contable, estados de cuenta y **cartas de cobro en Word/PDF** a partir de plantillas editables, con envío por correo.
- **Directorio de residentes:** propietarios, residentes, vehículos y mascotas, con exportación a Excel.
- **Registros:** formulario de actualización de datos con firma en pantalla y **constancia en PDF**.
- **PQR:** quejas, peticiones y reclamos con foto y seguimiento de estado.
- **Comunicados** con confirmación de lectura y **comprobantes de pago** subidos por los residentes.
- Ajustes del portal, umbral de mora, protocolos de urgencia y rutinas programadas (alertas y respaldos).

## Portal del residente (`/r/<conjunto>`)
Ingreso con número de apartamento y código, actualización de datos, anuncios, PQR, comprobantes de pago y consulta de saldo (si la administración lo habilita).

## Tecnologías
| Capa | Stack |
|---|---|
| Backend | Python, **FastAPI**, Uvicorn, sesiones firmadas (itsdangerous) |
| Vistas | Jinja2 (HTML del lado del servidor), CSS propio |
| Datos | **PostgreSQL** (psycopg 3 con pool), `schema.sql` |
| Documentos | python-docx (cartas y constancias), LibreOffice → PDF, openpyxl (Excel) |
| Correo | SMTP de Gmail con contraseña de aplicación y modo de prueba |
| Despliegue | systemd + Caddy (HTTPS) en un VPS Ubuntu, respaldos cifrados (`deploy/`) |

## Cómo correrlo (con datos de demostración)
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
createdb conjuntos && psql conjuntos -f schema.sql
export DATABASE_URL=postgresql:///conjuntos
python demo/generar_demo.py     # conjunto de demostración con datos 100 % ficticios
python auth.py crear admin@ejemplo.test "Admin" --conjunto demo   # pide la contraseña
uvicorn app:app --reload        # http://127.0.0.1:8000/login
```
Guía de despliegue en un servidor: [deploy/LEEME.md](deploy/LEEME.md).

> El repositorio no incluye datos reales de residentes (Ley 1581 de 2012, Habeas Data). Las credenciales de correo van en `correo/<conjunto>.json` (ver `correo/ejemplo.json.example`) y nunca se versionan.

## Mi rol
Análisis con la administradora, diseño de la base de datos, backend, interfaz, generación de documentos y despliegue.
