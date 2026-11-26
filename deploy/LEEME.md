# Dejar la plataforma fija en un servidor

Hoy corre en tu computador con un túnel temporal. Esto la pasa a un servidor que está siempre encendido, con
HTTPS propio, base de datos Postgres y respaldos diarios. Nada de esto depende de tu PC ni de ngrok.

## 1. Qué contratar

Un **servidor virtual (VPS) con Ubuntu 24.04**, con 2 CPU y **2 GB de RAM como mínimo** (LibreOffice, que genera los
PDF, usa cerca de 1 GB al convertir) y 20 GB de disco. Cuesta alrededor de 6 a 12 dólares al mes.

| Opción | Cuándo conviene |
|---|---|
| VPS de un proveedor colombiano (por ejemplo el mismo ColombiaHosting de UGC) | Datos dentro de Colombia; soporte en español. |
| VPS de Hetzner, DigitalOcean, Contabo u otro | Más barato; los datos quedan fuera del país (ver sección 6). |
| Render, Railway, Fly.io | Más fácil de operar, pero la base de datos gestionada suma costo y hay que construir un contenedor con LibreOffice. |

**Dominio:** lo ideal es uno propio (por ejemplo `conjuntos.tudominio.com` apuntando a la IP del servidor). Si no
quieres comprarlo todavía, el instalador acepta `auto` y usa un nombre del tipo `203-0-113-5.sslip.io`, con HTTPS válido.

### La opción gratuita: Oracle Cloud "Always Free"

Es el único servidor virtual **realmente gratis y siempre encendido** que sirve para esto. Necesita una tarjeta
(solo para verificar la identidad; no cobra si te quedas dentro de lo gratuito).

1. Crea la cuenta en <https://www.oracle.com/cloud/free/> y elige una región cercana (Bogotá no tiene; sirve São Paulo o Ashburn).
2. Crear instancia: imagen **Ubuntu 24.04**, forma **VM.Standard.A1.Flex** con **2 CPU y 12 GB** (cabe dentro del límite
   gratis aunque Oracle lo reduzca), y descarga la llave SSH que te ofrece.
3. En la red virtual de la instancia, en *Listas de seguridad → Reglas de entrada*, agrega los puertos **80 y 443** (TCP, origen 0.0.0.0/0).
4. Sigue los pasos de la sección 2 con la IP pública de la instancia (usuario `ubuntu`).

Advertencias reales: a veces dice "sin capacidad" al crear la instancia (reintenta otro día u otra región); Oracle puede
reclamar instancias casi sin uso, así que **el respaldo fuera del servidor no es opcional**; y los límites gratuitos cambian.
Si no lo logras, un VPS de 4 a 6 dólares al mes es la salida sencilla.

## 2. Pasos

En **tu computador**:

```
cd ~/conjuntos-admin
bash deploy/empaquetar.sh                      # genera respaldos/paquete-conjuntos-FECHA.tar.gz
scp respaldos/paquete-conjuntos-*.tar.gz usuario@IP_DEL_SERVIDOR:~
```

En el **servidor** (conectado por SSH):

```
tar -xzf paquete-conjuntos-*.tar.gz conjuntos/deploy/instalar.sh --strip-components=2
sudo bash instalar.sh auto paquete-conjuntos-*.tar.gz        # o: sudo bash instalar.sh conjuntos.tudominio.com paquete...
sudo -u conjuntos /opt/conjuntos/.venv/bin/python /opt/conjuntos/auth.py crear TU@CORREO "Tu nombre" --super
shred -u paquete-conjuntos-*.tar.gz                           # el paquete trae datos personales
```

Al terminar, el instalador imprime la dirección. Entra, ingresa con el usuario que creaste y **vuelve a conectar la
cuenta de Gmail** desde Cartas de cobro (la contraseña de aplicación no viaja en el paquete a propósito).

## 3. Antes de usarlo con residentes reales

- [ ] Publicar la **política de tratamiento de datos** (Registro de residentes → Política), revisada por un abogado.
- [ ] Mantener el **modo prueba de correos** hasta cargar la cartera actualizada y confirmar los textos.
- [ ] Cambiar las contraseñas de las cuentas (las del túnel salieron en conversaciones) con `auth.py crear`.
- [ ] En el servidor: entrar solo por **llave SSH** y desactivar la contraseña (`PasswordAuthentication no`).
- [ ] Probar un **respaldo y su restauración** en un equipo aparte (sección 4).
- [ ] Apagar el túnel de ngrok y avisar a la administradora de la dirección nueva.

## 4. Respaldos

El servidor guarda cada noche, a las 2:30, la base de datos y los archivos (firmas, constancias, comprobantes,
logo) en `/var/backups/conjuntos`, y borra los de más de 14 días. **Eso solo no es suficiente**: si el servidor se
pierde, se pierden también sus respaldos. Copia semanalmente los archivos a otro lugar (tu computador, otro
proveedor o un disco externo):

```
scp usuario@IP:/var/backups/conjuntos/db_* ~/respaldos-servidor/
```

Para restaurar la base: `sudo -u postgres createdb -O conjuntos conjuntos && sudo -u postgres pg_restore -d conjuntos --no-owner db_FECHA.dump`.

## 5. Actualizar la plataforma

Repite `empaquetar.sh` y `instalar.sh` con el mismo dominio: el código se reemplaza, **los archivos de los residentes
y la base de datos del servidor no se tocan** (el volcado solo se restaura la primera vez, cuando la base no existe).
Para ver si está viva: `curl https://TU-DOMINIO/salud`.

## 6. Datos personales

La plataforma guarda cédulas, correos, firmas y saldos de personas naturales (Ley 1581 de 2012). Si el servidor
queda fuera de Colombia, es una **transferencia internacional de datos**: verifica con un abogado el país del
proveedor y deja constancia en la política. Con un proveedor colombiano ese punto no aplica.
El servidor expone solo los puertos 22, 80 y 443; Postgres escucha únicamente en el propio servidor.

## 7. Qué no cubre esto

- Alta disponibilidad (si el servidor cae, la plataforma cae hasta que se levante).
- Un servidor de correo propio: los correos salen por la cuenta de Gmail conectada.
- Monitoreo avanzado. Para empezar basta con un chequeo gratuito de `https://TU-DOMINIO/salud` (UptimeRobot).
