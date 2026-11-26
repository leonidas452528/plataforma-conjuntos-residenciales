-- Esquema multi-conjunto. Todo cuelga de conjunto_id; toda consulta lo filtra.
-- Idempotente: se puede volver a correr (psql -d conjuntos -f schema.sql).

CREATE TABLE IF NOT EXISTS conjuntos (
    id           serial PRIMARY KEY,
    slug         text UNIQUE NOT NULL,
    nombre       text NOT NULL,
    nit          text,
    ciudad       text,
    direccion    text,
    correo_admin text,
    telefono     text,
    umbral_mora  numeric(14,0) NOT NULL DEFAULT 1000000,   -- saldo desde el cual una unidad es "en mora"
    fuente       jsonb NOT NULL DEFAULT '{}',              -- de dónde vienen los datos (gsheet, excel...)
    creado       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS usuarios (
    id        serial PRIMARY KEY,
    email     text NOT NULL,
    nombre    text NOT NULL,
    pass_hash text NOT NULL,
    rol       text NOT NULL DEFAULT 'admin' CHECK (rol IN ('super', 'admin')),
    activo    boolean NOT NULL DEFAULT true,
    creado    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS usuarios_email ON usuarios (lower(email));

CREATE TABLE IF NOT EXISTS usuario_conjunto (
    usuario_id  int NOT NULL REFERENCES usuarios ON DELETE CASCADE,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    PRIMARY KEY (usuario_id, conjunto_id)
);

CREATE TABLE IF NOT EXISTS unidades (
    id          serial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo      text NOT NULL,          -- como la administración la nombra: 11001, 1101...
    torre       text NOT NULL DEFAULT '',
    piso        int,
    numero      text,
    UNIQUE (conjunto_id, codigo)
);
CREATE INDEX IF NOT EXISTS unidades_torre ON unidades (conjunto_id, torre);

CREATE TABLE IF NOT EXISTS personas (
    id          serial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id   int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    rol         text NOT NULL CHECK (rol IN ('propietario', 'residente')),
    principal   boolean NOT NULL DEFAULT true,
    nombre      text NOT NULL,
    documento   text,
    correo      text,
    telefono    text,
    whatsapp    text
);
-- un propietario principal por unidad (permite upsert desde el importador)
CREATE UNIQUE INDEX IF NOT EXISTS personas_propietario ON personas (unidad_id)
    WHERE rol = 'propietario' AND principal;

-- Una fila por unidad y mes. Saldo ya consolida los rubros (anticipo viene negativo).
CREATE TABLE IF NOT EXISTS cartera_periodo (
    conjunto_id       int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id         int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    periodo           date NOT NULL,    -- primer día del mes
    admon             numeric(14,0) NOT NULL DEFAULT 0,
    anticipo          numeric(14,0) NOT NULL DEFAULT 0,
    intereses         numeric(14,0) NOT NULL DEFAULT 0,
    cuota_extra       numeric(14,0) NOT NULL DEFAULT 0,
    retro             numeric(14,0) NOT NULL DEFAULT 0,
    cargos_juridicos  numeric(14,0) NOT NULL DEFAULT 0,
    multa_asamblea    numeric(14,0) NOT NULL DEFAULT 0,
    multa_convivencia numeric(14,0) NOT NULL DEFAULT 0,
    otros             numeric(14,0) NOT NULL DEFAULT 0,
    saldo             numeric(14,0) NOT NULL DEFAULT 0,
    PRIMARY KEY (unidad_id, periodo)
);
-- cubre dashboard y listado: filtra por conjunto+periodo y ordena por saldo
CREATE INDEX IF NOT EXISTS cartera_conjunto_periodo ON cartera_periodo (conjunto_id, periodo, saldo DESC);

CREATE TABLE IF NOT EXISTS pagos (
    id          bigserial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id   int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    periodo     date NOT NULL,
    valor       numeric(14,0) NOT NULL,
    factura     text,
    fuente      text NOT NULL DEFAULT 'manual'
);
CREATE INDEX IF NOT EXISTS pagos_conjunto_periodo ON pagos (conjunto_id, periodo);

CREATE TABLE IF NOT EXISTS pqr (
    id           bigserial PRIMARY KEY,
    conjunto_id  int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id    int REFERENCES unidades ON DELETE SET NULL,
    radicado     text NOT NULL,
    tipo         text,
    canal        text,
    area         text,
    prioridad    text,
    estado       text NOT NULL DEFAULT 'Abierta',
    asunto       text,
    descripcion  text,
    solicitante  text,
    creado       timestamptz NOT NULL DEFAULT now(),
    fecha_limite timestamptz,
    UNIQUE (conjunto_id, radicado)
);
CREATE INDEX IF NOT EXISTS pqr_listado ON pqr (conjunto_id, estado, creado DESC);

-- Bitácora de cartas de cobro: qué se envió, a quién, por qué canal.
CREATE TABLE IF NOT EXISTS cartas_log (
    id          bigserial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id   int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    periodo     date NOT NULL,
    saldo       numeric(14,0) NOT NULL,
    canal       text NOT NULL CHECK (canal IN ('correo', 'whatsapp', 'pdf')),
    estado      text NOT NULL,
    detalle     text,
    creado      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cartas_conjunto ON cartas_log (conjunto_id, creado DESC);

CREATE INDEX IF NOT EXISTS cartas_unidad_periodo ON cartas_log (unidad_id, periodo, creado DESC);

-- Si tiene valor, TODO correo del conjunto se redirige a esta dirección (modo prueba).
-- Para enviar de verdad a los propietarios hay que vaciarla a propósito:  UPDATE conjuntos SET correo_pruebas = NULL ...
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS correo_pruebas text;

-- Nota de la administración sobre la PQR. El importador no la toca.
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS notas text;

-- Gestión de la PQR dentro de la plataforma. Tras la primera importación estos campos son de la
-- plataforma: el importador ya no los pisa con lo que diga el Sheet.
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS nivel       smallint NOT NULL DEFAULT 0;  -- 0 normal, 1 alta, 2 urgente (por el texto)
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS motivo      text;                         -- palabras que la subieron
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS responsable text;
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS respuesta   text;
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS cerrada     timestamptz;

-- Portal del residente ---------------------------------------------------------------------
-- Ingreso con apto + código que entrega la administración. Solo se guarda el hash del código.
CREATE TABLE IF NOT EXISTS portal_acceso (
    unidad_id      int PRIMARY KEY REFERENCES unidades ON DELETE CASCADE,
    conjunto_id    int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo_hash    text NOT NULL,
    creado         timestamptz NOT NULL DEFAULT now(),   -- reemitir el código cambia esto y cierra sesiones viejas
    ultimo_ingreso timestamptz
);

CREATE TABLE IF NOT EXISTS comprobantes (
    id          bigserial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id   int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    valor       numeric(14,0) NOT NULL CHECK (valor > 0),
    fecha_pago  date NOT NULL,
    referencia  text,
    archivo     text NOT NULL,          -- nombre aleatorio dentro de uploads/<slug>/
    tipo_mime   text NOT NULL,
    estado      text NOT NULL DEFAULT 'Pendiente' CHECK (estado IN ('Pendiente', 'Verificado', 'Rechazado')),
    nota        text,
    creado      timestamptz NOT NULL DEFAULT now(),
    revisado    timestamptz
);
CREATE INDEX IF NOT EXISTS comprobantes_estado ON comprobantes (conjunto_id, estado, creado DESC);
CREATE INDEX IF NOT EXISTS comprobantes_unidad ON comprobantes (unidad_id, creado DESC);

-- El residente solo ve su saldo si la administración lo habilita (la cartera debe estar al día).
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS portal_saldo boolean NOT NULL DEFAULT false;
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS adjunto      text;
ALTER TABLE pqr ADD COLUMN IF NOT EXISTS adjunto_mime text;

-- Logo del conjunto (archivo en uploads/<slug>/). Solo PNG o JPG: python-docx lo inserta en las cartas.
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS logo      text;
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS logo_mime text;

-- Cargas de Excel de cartera: cada archivo subido queda registrado con lo que se detectó y lo que no cuadró.
CREATE TABLE IF NOT EXISTS cargas_cartera (
    id             bigserial PRIMARY KEY,
    conjunto_id    int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    periodo        date NOT NULL,
    archivo_nombre text NOT NULL,
    archivo        text NOT NULL,                    -- nombre aleatorio en uploads/<slug>/cargas/
    hoja           text,
    estado         text NOT NULL DEFAULT 'Vista previa' CHECK (estado IN ('Vista previa', 'Aplicada', 'Descartada')),
    resumen        jsonb NOT NULL DEFAULT '{}',
    novedades      jsonb NOT NULL DEFAULT '[]',
    usuario        text,
    creado         timestamptz NOT NULL DEFAULT now(),
    aplicada       timestamptz
);
CREATE INDEX IF NOT EXISTS cargas_conjunto ON cargas_cartera (conjunto_id, creado DESC);

-- Totales mensuales que lleva la contadora (hoja "Informe Cartera"): da la tendencia antes de tener cada mes por unidad.
CREATE TABLE IF NOT EXISTS cartera_historico (
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    periodo     date NOT NULL,
    concepto    text NOT NULL,
    valor       numeric(16,0) NOT NULL,
    PRIMARY KEY (conjunto_id, periodo, concepto)
);

-- Comunicados: circulares con alcance (todos, una torre o una unidad) y acuse de recibido desde el portal.
CREATE TABLE IF NOT EXISTS comunicados (
    id             bigserial PRIMARY KEY,
    conjunto_id    int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    titulo         text NOT NULL,
    cuerpo         text NOT NULL,
    alcance        text NOT NULL DEFAULT 'todos' CHECK (alcance IN ('todos', 'torre', 'unidad')),
    torre          text,
    unidad_id      int REFERENCES unidades ON DELETE SET NULL,
    requiere_acuse boolean NOT NULL DEFAULT false,
    vence          date,
    estado         text NOT NULL DEFAULT 'Borrador' CHECK (estado IN ('Borrador', 'Publicado', 'Archivado')),
    creado_por     text,
    creado         timestamptz NOT NULL DEFAULT now(),
    publicado      timestamptz
);
CREATE INDEX IF NOT EXISTS comunicados_conjunto ON comunicados (conjunto_id, estado, publicado DESC);

CREATE TABLE IF NOT EXISTS comunicado_acuses (
    comunicado_id bigint NOT NULL REFERENCES comunicados ON DELETE CASCADE,
    unidad_id     int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    fecha         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (comunicado_id, unidad_id)
);

-- Registro de propietarios, residentes y aceptación de datos (visitantes): reemplaza las pestañas del Sheet.
-- Regla de vigencia: cada actualización es una fila nueva; solo la última de cada unidad y tipo es vigente.
CREATE TABLE IF NOT EXISTS registros (
    id               bigserial PRIMARY KEY,
    conjunto_id      int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id        int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    tipo             text NOT NULL CHECK (tipo IN ('propietario', 'residente', 'dp')),
    radicado         text NOT NULL,
    vigente          boolean NOT NULL DEFAULT false,      -- siempre false para 'dp'
    nombre           text,                                 -- quien firma (para listados)
    documento        text,
    correo           text,
    datos            jsonb NOT NULL,                       -- el contenido completo del formulario
    politica_version text NOT NULL,                        -- huella del texto de política que aceptó
    huella           text NOT NULL,                        -- SHA-256 de datos + firma: evidencia de integridad
    firma            text NOT NULL,                        -- archivo PNG en uploads/<slug>/firmas/
    pdf              text,                                 -- constancia en uploads/<slug>/registros/
    canal            text NOT NULL DEFAULT 'portal',       -- portal | oficina | porteria
    creado_por       text,
    creado           timestamptz NOT NULL DEFAULT now(),
    estado_envio     text NOT NULL DEFAULT 'Sin enviar' CHECK (estado_envio IN ('Sin enviar', 'Enviado', 'Pendiente', 'Prueba')),
    enviado          timestamptz,
    token            text NOT NULL,                        -- enlace "confirmar recepción"
    confirmado       timestamptz,
    UNIQUE (conjunto_id, radicado),
    UNIQUE (token)
);
CREATE UNIQUE INDEX IF NOT EXISTS registros_vigente ON registros (unidad_id, tipo) WHERE vigente;
CREATE INDEX IF NOT EXISTS registros_listado ON registros (conjunto_id, tipo, creado DESC);

-- Texto de la política de tratamiento de datos (lo define y revisa la administración) y coeficiente de copropiedad.
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS politica_texto text;
ALTER TABLE conjuntos ADD COLUMN IF NOT EXISTS politica_actualizada timestamptz;
ALTER TABLE unidades  ADD COLUMN IF NOT EXISTS coeficiente numeric(9,6);

-- ===================== MANTENIMIENTO, RUTINAS Y PROTOCOLOS (procesos 9 a 12) =====================
-- Un operario solo ejecuta rutinas; no ve cartera ni datos de residentes.
ALTER TABLE usuarios DROP CONSTRAINT IF EXISTS usuarios_rol_check;
ALTER TABLE usuarios ADD CONSTRAINT usuarios_rol_check CHECK (rol IN ('super', 'admin', 'operario'));

CREATE TABLE IF NOT EXISTS tipos_equipo (
    conjunto_id    int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    nombre         text NOT NULL,
    frecuencia_dias int NOT NULL CHECK (frecuencia_dias > 0),
    descripcion    text,
    PRIMARY KEY (conjunto_id, nombre)
);

CREATE TABLE IF NOT EXISTS equipos (   -- hoja de vida: una fila por equipo, se actualiza en el lugar
    id                   serial PRIMARY KEY,
    conjunto_id          int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo               text NOT NULL,
    tipo                 text NOT NULL,
    marca                text, modelo text, serial text,
    fecha_instalacion    date,
    ubicacion            text,
    proveedor_instalador text,
    garantia_hasta       date,
    especificaciones     text,
    historial            jsonb NOT NULL DEFAULT '[]',     -- piezas cambiadas a lo largo del tiempo
    ultimo_mantenimiento date,
    activo               boolean NOT NULL DEFAULT true,
    UNIQUE (conjunto_id, codigo)
);

CREATE TABLE IF NOT EXISTS proveedores (
    id               serial PRIMARY KEY,
    conjunto_id      int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    nombre           text NOT NULL,
    tipo_servicio    text NOT NULL,
    contacto         text, telefono text, correo text,
    contrato_vigente boolean NOT NULL DEFAULT true,
    fecha_fin_contrato date
);

CREATE TABLE IF NOT EXISTS prioridades_mantenimiento (
    id          serial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    orden       int NOT NULL,
    condicion   text NOT NULL,
    nivel       text NOT NULL CHECK (nivel IN ('Muy Alta', 'Alta', 'Media', 'Baja'))
);

CREATE TABLE IF NOT EXISTS ordenes_servicio (
    id               bigserial PRIMARY KEY,
    conjunto_id      int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo           text NOT NULL,
    equipo_id        int NOT NULL REFERENCES equipos ON DELETE CASCADE,
    proveedor_id     int REFERENCES proveedores ON DELETE SET NULL,
    motivo           text NOT NULL,
    reporte          text,
    prioridad        text NOT NULL,
    fecha_solicitud  date NOT NULL DEFAULT current_date,
    destinatario     text,
    plazo_ejecucion  date,
    puntos_requeridos text,
    fecha_ejecucion  date,
    detalle_labor    text,
    piezas           jsonb NOT NULL DEFAULT '[]',
    estado           text NOT NULL DEFAULT 'Abierta' CHECK (estado IN ('Abierta', 'En ejecución', 'Cerrada', 'Cancelada')),
    creado_por       text,
    creado           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conjunto_id, codigo)
);
CREATE INDEX IF NOT EXISTS ordenes_estado ON ordenes_servicio (conjunto_id, estado, fecha_solicitud DESC);

CREATE TABLE IF NOT EXISTS bitacora_mantenimiento (   -- crece con cada evento
    id           bigserial PRIMARY KEY,
    conjunto_id  int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    equipo_id    int NOT NULL REFERENCES equipos ON DELETE CASCADE,
    tipo         text NOT NULL CHECK (tipo IN ('Preventivo', 'Correctivo')),
    fecha        date NOT NULL,
    descripcion  text NOT NULL,
    piezas       jsonb NOT NULL DEFAULT '[]',
    tecnico      text,
    proveedor    text,
    orden_id     bigint REFERENCES ordenes_servicio ON DELETE SET NULL,
    creado_por   text,
    creado       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS bitacora_equipo ON bitacora_mantenimiento (equipo_id, fecha DESC);

CREATE TABLE IF NOT EXISTS monitoreos (
    id           bigserial PRIMARY KEY,
    conjunto_id  int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    equipo_id    int NOT NULL REFERENCES equipos ON DELETE CASCADE,
    fecha_inicio date NOT NULL DEFAULT current_date,
    periodicidad text NOT NULL DEFAULT 'Semanal',
    motivo       text NOT NULL,
    activo       boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS bitacora_monitoreo (
    id           bigserial PRIMARY KEY,
    monitoreo_id bigint NOT NULL REFERENCES monitoreos ON DELETE CASCADE,
    fecha        date NOT NULL DEFAULT current_date,
    observacion  text NOT NULL,
    responsable  text
);

-- Rutinas de aseo, seguridad y mantenimiento: se ejecutan por punto de control, aun sin conexión.
CREATE TABLE IF NOT EXISTS rutinas (
    id          serial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo      text NOT NULL,
    nombre      text NOT NULL,
    sector      text NOT NULL CHECK (sector IN ('Limpieza', 'Seguridad', 'Mantenimiento')),
    periodicidad text NOT NULL CHECK (periodicidad IN ('Diaria', 'Semanal', 'Mensual')),
    puntos      jsonb NOT NULL DEFAULT '[]',
    activa      boolean NOT NULL DEFAULT true,
    UNIQUE (conjunto_id, codigo)
);
CREATE TABLE IF NOT EXISTS ejecucion_rutinas (
    id          bigserial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    rutina_id   int NOT NULL REFERENCES rutinas ON DELETE CASCADE,
    punto       text NOT NULL,
    operario    text NOT NULL,
    ts_local    timestamptz NOT NULL,                  -- cuándo ocurrió, según el dispositivo
    ts_sync     timestamptz NOT NULL DEFAULT now(),    -- cuándo llegó al servidor
    foto        text,
    observaciones text,
    cumplido    boolean NOT NULL,
    uuid        text NOT NULL,                         -- lo genera el dispositivo: reenviar no duplica
    UNIQUE (conjunto_id, uuid)
);
CREATE INDEX IF NOT EXISTS ejecucion_rutina_fecha ON ejecucion_rutinas (rutina_id, ts_local DESC);

-- Protocolos y controles (p. ej. mudanzas: solicitud → aprobación → checklist antes → después → comparación).
CREATE TABLE IF NOT EXISTS protocolos (
    id               serial PRIMARY KEY,
    conjunto_id      int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    codigo           text NOT NULL,
    nombre           text NOT NULL,
    tipo             text NOT NULL CHECK (tipo IN ('Simple', 'Con_Aprobacion_Antes_Despues')),
    periodicidad     text,
    dias_anticipacion int NOT NULL DEFAULT 0,
    checklist        jsonb NOT NULL DEFAULT '[]',
    activo           boolean NOT NULL DEFAULT true,
    UNIQUE (conjunto_id, codigo)
);
CREATE TABLE IF NOT EXISTS controles (
    id               bigserial PRIMARY KEY,
    conjunto_id      int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    protocolo_id     int NOT NULL REFERENCES protocolos ON DELETE CASCADE,
    codigo           text NOT NULL,
    unidad_id        int REFERENCES unidades ON DELETE SET NULL,
    solicitante      text,
    fecha_solicitud  date NOT NULL DEFAULT current_date,
    fecha_programada date NOT NULL,
    aprobacion       text NOT NULL DEFAULT 'Pendiente' CHECK (aprobacion IN ('Pendiente', 'Aprobado', 'Rechazado')),
    fase             text NOT NULL DEFAULT 'Solicitud' CHECK (fase IN ('Solicitud', 'Checklist_Antes', 'Checklist_Despues', 'Cerrado')),
    antes            jsonb,
    despues          jsonb,
    danos            jsonb NOT NULL DEFAULT '[]',
    nota             text,
    descuento_solicitado boolean NOT NULL DEFAULT false,
    correo           text,
    creado_por       text,
    creado           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conjunto_id, codigo)
);
CREATE INDEX IF NOT EXISTS controles_fase ON controles (conjunto_id, fase, fecha_programada);

-- Solicitudes de clave del portal: el residente la pide; la primera vez por correo se emite sola, el resto lo atiende la administración.
CREATE TABLE IF NOT EXISTS solicitudes_clave (
    id          bigserial PRIMARY KEY,
    conjunto_id int NOT NULL REFERENCES conjuntos ON DELETE CASCADE,
    unidad_id   int NOT NULL REFERENCES unidades ON DELETE CASCADE,
    canal       text NOT NULL CHECK (canal IN ('correo', 'whatsapp')),
    estado      text NOT NULL DEFAULT 'Pendiente' CHECK (estado IN ('Pendiente', 'Atendida', 'Descartada')),
    motivo      text,                       -- por qué no se emitió sola
    creado      timestamptz NOT NULL DEFAULT now(),
    atendida    timestamptz
);
CREATE INDEX IF NOT EXISTS solicitudes_clave_pend ON solicitudes_clave (conjunto_id, estado, creado DESC);
