# Despliegue — Biblioteca Servidor

Documentación de desarrollo, parte 1 de 2. Para cómo está organizado el código, ver [`estructura.md`](./estructura.md). Para la guía de uso del panel, ver [`../usuario.md`](../usuario.md).

## Requisitos

- Docker + Docker Compose v2 (recomendado), **o** Python 3.11+ y MySQL 8.4 accesible si se despliega sin Docker.
- Red local entre la PC maestra (donde corre este servidor) y las PCs hijas (kioscos de `biblioteca_cliente`).
- Opcional: túnel Cloudflare (`cloudflared/`, no incluido en este repo) para exponer el panel fuera de la red local sin abrir puertos.

## Opción recomendada: Docker Compose

Hay **dos archivos independientes**, ninguno se combina con el otro vía `-f`:

| Archivo | Uso | Diferencias clave |
|---|---|---|
| `docker-compose.yml` | Desarrollo (`docker compose up` por defecto) | Monta `./servidor` como volumen, `uvicorn --reload` (hot-reload sin rebuild). Publica la API solo en `127.0.0.1:8000` y MySQL en `127.0.0.1:3307` (MySQL Workbench / `mysql` CLI) — no es alcanzable desde los kioscos |
| `docker-compose.prod.yml` | Producción (standalone) | No monta código (la imagen ya lo trae copiado), sin `--reload`, publica la API en `SERVER_BIND_IP:8000`, **no publica el puerto de MySQL** al host — `servidor` llega a `db` por la red interna de Compose. Rota los logs y endurece el contenedor (solo lectura, sin capabilities) |

Ambos levantan los mismos dos servicios:
- **`db`**: `mysql:8.4`, healthcheck vía `mysqladmin ping`, volumen persistente `db_data`, timezone `America/El_Salvador`.
- **`servidor`**: build desde `./servidor`, puerto `8000`, espera a que `db` esté `healthy`.

### Pasos

```bash
cp .env.example .env
```

Editar `.env` (ver tabla completa de variables más abajo). Como mínimo hay que rellenar:

- `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `MYSQL_ROOT_PASSWORD` (`openssl rand -hex 24` para las contraseñas)
- `SECRET_KEY` — **obligatoria**, viene vacía en el ejemplo (`openssl rand -hex 32`)
- `ADMIN_USER` y `ADMIN_PASS_HASH` propio (ver abajo)
- `SERVER_BIND_IP` — **obligatoria en producción** (`docker-compose.prod.yml` no arranca sin ella): IP de la PC maestra en la LAN de los kioscos
- `KIOSK_API_KEY` — opcional, solo como respaldo mientras se migran PCs a una key propia (ver más abajo); dejarla vacía cierra esa vía de respaldo

`ADMIN_PASS_HASH` trae un valor de EJEMPLO (contraseña `cambiar-esta-contrasena`, pública en este repo) que el servidor **rechaza** al sembrar el admin inicial — dejarlo tal cual deja el panel sin ningún administrador. Generar un hash propio sin exponer la contraseña a quien despliega:

```bash
python3 servidor/generar_hash_admin.py
```

Levantar los contenedores:

```bash
# desarrollo
docker compose up -d --build

# producción
docker compose -f docker-compose.prod.yml up -d --build
```

En desarrollo el backend queda disponible en `http://localhost:8000`, el panel en `http://localhost:8000/` o `/panel`. En producción, en `http(s)://<SERVER_BIND_IP>:8000/`.

Comprobar que arrancó bien: `docker compose -f docker-compose.prod.yml ps` debe mostrar `servidor` como `healthy`, y en `docker compose -f docker-compose.prod.yml logs servidor` debe aparecer `Administrador inicial '<usuario>' creado` la primera vez. Si en cambio aparece un error sobre `ADMIN_PASS_HASH`, no se creó ningún administrador: corregir el `.env` y reiniciar.

### Datos de demostración (opcional)

Solo para desarrollo o una demo — **no** correrlo contra la base de producción (`--reset` borra los datos). Pobla estudiantes, PCs, hardware, estado en vivo y sesiones históricas de ejemplo (útil para ver tablas/gráficos sin cargar datos reales):

```bash
docker compose exec -T servidor python seed_demo.py --reset
```

`--reset` repite la demo desde cero.

## Opción alternativa: local sin Docker

Requiere Python 3.11+ y un MySQL 8.4 accesible con la base ya creada. `DB_USER`, `DB_PASSWORD` y `SECRET_KEY` son obligatorias (el servidor no arranca sin ellas); `DB_HOST` (default `localhost`), `DB_PORT` (default `3306`) y `DB_NAME` (default `biblioteca`) son opcionales.

```bash
cd servidor
pip install -r requirements.txt
set -a; . ../.env; set +a      # exporta las variables del .env
uvicorn main:app --reload
```

## Variables de entorno (`.env`)

| Variable | Obligatoria | Descripción |
|---|---|---|
| `ADMIN_USER` | Sí | Usuario admin inicial. Solo se usa una vez para sembrar el primer administrador en la BD si la tabla `admins` está vacía; después el admin cambia su contraseña desde el panel y este valor deja de importar. |
| `ADMIN_PASS_HASH` | Sí | Hash PBKDF2-HMAC-SHA256 (`pbkdf2_sha256$<iter>$<salt>$<hash>`, 600 000 iteraciones) de la contraseña inicial. **No es texto plano.** Generar con `python3 servidor/generar_hash_admin.py`. |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` | Sí | Credenciales de la base de datos MySQL. Al crear el volumen, `servidor/scripts/mysql-init/` deja a `DB_USER` solo con `SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES` sobre la base (sin `DROP` de tablas, `GRANT`, `LOCK TABLES`, triggers ni rutinas). Solo se aplica a volúmenes nuevos: en uno creado antes, hacerlo a mano con root. |
| `MYSQL_ROOT_PASSWORD` | Sí | Contraseña root del contenedor MySQL. La app no la usa; solo `restore_db.sh`. |
| `DB_SSL_CA` | No | Ruta *dentro del contenedor* a un CA cert para cifrar la conexión servidor→MySQL. Sin efecto mientras `db` y `servidor` compartan la red interna de Compose (caso por defecto); solo hace falta si la base de datos se aloja fuera de esa red (managed DB en la nube, otra máquina) — puede colocarse dentro de `/certs`, reutilizando el mismo volumen que `TLS_CERTS_DIR`. |
| `SECRET_KEY` | Sí | Firma de los JWT. Viene vacía en `.env.example` — si se deja vacía (o ausente), el servidor **aborta al arrancar** con `RuntimeError` (`_require_env` en `servidor/routers/auth.py`); no existe ningún fallback ni JWT firmado con secreto vacío. Generar con `openssl rand -hex 32`. |
| `KIOSK_API_KEY` | No | Respaldo compartido del header `X-Kiosk-Key`, solo se usa cuando una PC todavía no tiene su propia key (ver "API key de cada PC" abajo); cada uso queda registrado en los logs con advertencia. Una PC que ya tiene key propia no acepta la clave compartida, y con ella cada PC solo puede escribir sus propios datos. Si queda vacía, ese respaldo queda siempre cerrado y todas las PCs deben tener su key propia generada desde el panel. |
| `SERVER_BIND_IP` | Sí (solo producción) | IP del host en la que `docker-compose.prod.yml` publica el puerto `8000` (p. ej. la IP de la PC maestra en la LAN de los kioscos, `192.168.1.10`). Si falta, `docker compose` se niega a levantar el stack. Existe porque Docker publica los puertos con reglas de iptables propias que **se saltan UFW/firewalld**: publicado en `0.0.0.0`, un `ufw deny 8000` no impediría llegar a la API desde otras redes del host (Wi-Fi de invitados, otra NIC, VPN). Con `127.0.0.1` solo es accesible desde el propio host (útil si todo el tráfico entra por un proxy/túnel local). El compose de desarrollo no la usa. |
| `CORS_ORIGINS` | No | Orígenes separados por coma para acceso cross-origin. Vacío = sin CORS extra (el panel se sirve desde el mismo origen que la API). |
| `LOGIN_MAX_INTENTOS` | No | Default 5. Intentos fallidos de `/auth/login` antes de bloquear temporalmente la IP. |
| `LOGIN_BLOQUEO_MINUTOS` | No | Default 15. Minutos de bloqueo tras exceder `LOGIN_MAX_INTENTOS`. |
| `TOKEN_EXPIRE_HOURS` | No | Default 24. Horas de validez de la sesión del panel (JWT). Cambiar la contraseña o cerrar sesión la invalida antes. |
| `ESTUDIANTES_MAX_LECTURAS_MIN` | No | Default 30. Consultas por minuto **de cada PC** a `GET /estudiantes/{carnet}` con su API key. El panel (JWT) no tiene este límite. |
| `KIOSKO_MAX_ESCRITURAS_MIN` | No | Default 60. Escrituras por minuto **de cada PC** con su API key (`/sync`, `/estado`, `/pcs/{id}/hardware`, alta/edición de estudiantes; en `/sync` cada estudiante nuevo cuenta como una escritura más). Con el heartbeat de 30 s un kiosko usa unas 4–5 por minuto. |
| `TRUSTED_PROXIES` | No | IPs separadas por coma de reverse proxies/túneles de confianza (p. ej. Cloudflare Tunnel) autorizados a añadir a `X-Forwarded-For` la IP real del cliente para el rate limiting de `/auth/login`. Se toma la IP más a la derecha del header que no sea uno de estos proxies, porque lo que queda a su izquierda lo puede fijar el propio cliente. Vacío (default) = nunca se confía en el header, siempre se usa la IP de la conexión TCP directa. Solo hace falta si el servidor corre detrás de un proxy — si no, todas las conexiones legítimas compartirían la IP del proxy y un solo atacante podría bloquear a todos los administradores. Hay que poner la IP con la que el proxy llega **al contenedor**: si `cloudflared` corre en el mismo host suele ser la puerta de enlace de la red de Docker (p. ej. `172.18.0.1`); se puede confirmar con un login fallido a propósito, que queda en los logs como `Login fallido desde <ip>`. |
| `MAX_BODY_SIZE_BYTES` | No | Default 5 000 000 (5MB). Límite de tamaño de body para `POST`/`PUT`/`PATCH`. |
| `SYNC_MAX_SESIONES` | No | Default 100. Máximo de sesiones por lote en `POST /sync`. |
| `ENABLE_METRICS` | No | Default deshabilitado. En `true`/`1`/`yes` habilita `GET /metrics` (Prometheus, sin autenticación propia — ver **Observabilidad**). |
| `ENABLE_API_DOCS` | No | Default deshabilitado. En `true`/`1`/`yes` habilita `/docs`, `/redoc` y `/openapi.json` (documentación interactiva de la API, sin autenticación). Dejar apagado en producción; solo activar para desarrollo local o debugging puntual. |
| `TLS_CERT_PATH` / `TLS_KEY_PATH` | No (recomendado) | Rutas *dentro del contenedor* al certificado/clave del servidor. Vacías = uvicorn sirve HTTP plano. Ver sección **TLS** abajo. |
| `TLS_CERTS_DIR` | No | Default `./certs`. Carpeta en el **host** que `docker-compose.prod.yml` monta en `/certs` (solo lectura) dentro del contenedor — ahí es donde deben estar los archivos que apuntan `TLS_CERT_PATH`/`TLS_KEY_PATH`. **Nunca** debe contener `ca.key` (el contenedor aborta si la encuentra). |
| `BEHIND_HTTPS_PROXY` | No (sí si se usa el túnel) | Default deshabilitado. En `true`/`1`/`yes` indica que el panel se publica por HTTPS a través de un proxy/túnel que termina TLS delante de este servidor (p. ej. Cloudflare Tunnel), así que a uvicorn le llega HTTP plano. Fuerza `Secure` en las cookies de sesión del panel (`access_token`, `csrf_token`) y activa HSTS, que de otro modo solo se activan con `TLS_CERT_PATH`/`TLS_KEY_PATH`. Con esto activo el panel solo se puede usar por la URL HTTPS: por `http://<ip-lan>:8000` el navegador descarta las cookies y el login no se mantiene. No afecta a los kioscos (se autentican por header, no por cookie). |
| `UVICORN_WORKERS` | No | No se usa para nada (`docker-entrypoint.sh` nunca le agrega `--workers` a uvicorn): existe solo para que, si alguien la fija en un valor distinto de `1` pensando en escalar el servicio, el contenedor aborte al arrancar en vez de correr con el rate limiting de `servidor/routers/auth.py` roto en silencio (ver más abajo). |

## TLS (cifrado entre los kioscos y este servidor)

Sin TLS, la PII de estudiantes y el header `X-Kiosk-Key` que envían los kioscos viajan **en texto plano** por la LAN del laboratorio — cualquiera en la misma red puede leerlos o alterarlos en tránsito. `biblioteca_cliente` ya rehúsa arrancar con `SERVER_URL` en `http://` hacia un host que no es `localhost`, salvo que se asuma el riesgo a propósito — ver su `docs/desarrollo/despliegue.md`.

Como el servidor normalmente solo tiene una IP de LAN (sin dominio público), no aplica una CA pública tipo Let's Encrypt. `servidor/scripts/generar_ca.sh` genera una **CA interna propia** y un certificado para la IP del servidor:

```bash
cd servidor
./scripts/generar_ca.sh 192.168.x.x      # IP real de la PC maestra en la LAN
```

Esto crea dos directorios en la raíz del repo (junto a este `docker-compose.prod.yml`, ambos gitignored — **nunca se versionan**):

| Archivo | Qué es | A dónde va |
|---|---|---|
| `ca/ca.key` | Clave privada de la CA | Guardarla offline (USB, gestor de contraseñas) y **borrarla de la PC maestra**. Nunca copiarla a `certs/`: ese directorio se monta dentro del contenedor, y con esta clave cualquiera que lo comprometa podría firmar certificados que los 16 kioscos aceptarían como del servidor. El contenedor se niega a arrancar si la encuentra ahí. Solo hace falta de nuevo para renovar el certificado del servidor. |
| `ca/ca.pem`, `certs/ca.pem` | Certificado público de la CA (misma copia) | Copiar a `cliente/ca.pem` en **cada uno de los 16 kioscos** — `config.ini` → `[servidor] ca_cert`. |
| `certs/server.key` | Clave privada del servidor | Queda en la PC maestra. `TLS_KEY_PATH` en el `.env`. |
| `certs/server.pem` | Certificado del servidor, firmado por la CA | `TLS_CERT_PATH` en el `.env`. |

Los directorios se pueden cambiar con el segundo y tercer argumento (`generar_ca.sh <host> [directorio-certs] [directorio-ca]`); el script rechaza que sean el mismo.

En el `.env` del servidor:

```
TLS_CERT_PATH=/certs/server.pem
TLS_KEY_PATH=/certs/server.key
```

(`/certs` es la ruta *dentro del contenedor* — `docker-compose.prod.yml` monta `TLS_CERTS_DIR`, default `./certs`, ahí adentro.) Al levantar `docker compose -f docker-compose.prod.yml up -d --build` con esas variables configuradas, `servidor/docker-entrypoint.sh` le agrega automáticamente `--ssl-certfile`/`--ssl-keyfile` a `uvicorn`.

El certificado del servidor vence en ~825 días (2.25 años) — no hay renovación automática como con una CA pública, calendarizarla con `renovar_cert_servidor.sh` (reusa la misma CA), o `generar_ca.sh` si también hace falta rotar la CA.

`servidor/scripts/verificar_vencimiento_cert.sh` avisa (código de salida != 0) cuando el certificado de servidor o la CA están a menos de 60 días de vencer, para no depender de acordarse manualmente. Agregarlo a cron en la PC maestra (semanal, por ejemplo):

```
0 8 * * 1 cd /ruta/al/repo && ./servidor/scripts/verificar_vencimiento_cert.sh >> /var/log/biblioteca-certs.log 2>&1
```

Renovar (certificado de servidor solamente, reusando la CA existente — no hace falta redistribuir nada a los kioscos). Necesita `ca.key`: traerla del respaldo offline a `ca/` (o pasar su directorio como tercer argumento) y retirarla otra vez al terminar:

```bash
cd servidor
./scripts/renovar_cert_servidor.sh 192.168.x.x
docker compose -f ../docker-compose.prod.yml restart servidor
```

(Si en cambio hace falta rotar también la CA, borrar `ca/ca.key`/`ca/ca.pem` a mano y correr `generar_ca.sh` de nuevo — eso sí exige redistribuir el `ca.pem` nuevo a los 16 kioscos.)

`docker-compose.yml` (desarrollo) no necesita nada de esto: corre sobre `localhost`, que sí está permitido en `http://` sin restricción.

### Conexión servidor→MySQL

Por defecto (`DB_SSL_CA` vacía) esta conexión va sin cifrar, sin impacto práctico mientras `db` y `servidor` compartan la red interna de Docker Compose, como en ambos `docker-compose*.yml` de este repo. Si en algún momento la base de datos se mueve fuera de esa red (un managed DB en la nube, otra máquina de la LAN), fijar `DB_SSL_CA` con la ruta al CA cert correspondiente — normalmente lo entrega el propio proveedor de la base de datos; puede colocarse dentro de `/certs` para reutilizar el volumen que ya monta `TLS_CERTS_DIR`.

## Backups de MySQL

El volumen `db_data` no tiene ningún mecanismo de backup automático por sí solo (un `docker compose down -v` o un disco corrupto se lleva todo). `servidor/scripts/backup_db.sh` vuelca la base vía `mysqldump` (sin detener el contenedor) a un `.sql.gz`, y conserva los últimos 14 por defecto:

```bash
# desde la raíz del repo
./servidor/scripts/backup_db.sh /ruta/a/backups docker-compose.prod.yml
```

Para que corra solo, agregarlo a cron en la PC maestra (diario a las 3am, por ejemplo):

```
0 3 * * * cd /ruta/al/repo && ./servidor/scripts/backup_db.sh /ruta/a/backups docker-compose.prod.yml >> /var/log/biblioteca-backup.log 2>&1
```

Restaurar (DESTRUCTIVO — sobreescribe la base actual):

```bash
./servidor/scripts/restore_db.sh /ruta/a/backups/biblioteca-20260913-030000.sql.gz docker-compose.prod.yml
```

El restore usa root (`MYSQL_ROOT_PASSWORD` del `.env`) porque el volcado hace `DROP TABLE` y `LOCK TABLES`, que el usuario de la app no tiene.

Los backups tienen la misma PII de estudiantes que la base — guardarlos fuera de la PC maestra (otro disco, almacenamiento cifrado) y nunca en el propio repo (`*.sql.gz` y `/backups/` están en `.gitignore`).

## Observabilidad

Los logs de los contenedores (`docker compose -f docker-compose.prod.yml logs`) rotan solos: 5 archivos de 10 MB por servicio. En ellos los carnets aparecen como seudónimo (`est-…`, HMAC con `SECRET_KEY`, ver `servidor/seudonimo.py`) y no en claro. Para buscar los eventos de un estudiante concreto, calcular su seudónimo con `docker compose -f docker-compose.prod.yml exec servidor python seudonimo.py AB12345`.

Más allá del `HEALTHCHECK` de Docker (que solo dice si el proceso responde), `GET /metrics` expone métricas en formato Prometheus (conteo y latencia de requests por endpoint/método/status — nada de negocio ni PII). Apagado por defecto; activarlo con `ENABLE_METRICS=true` en el `.env`. Sin autenticación propia — si se activa en producción, restringir el acceso a nivel de red (`SERVER_BIND_IP` y, si hace falta, reglas en la cadena `DOCKER-USER` de iptables, no UFW/firewalld, que Docker se salta) para que solo el scraper de Prometheus llegue a ese puerto.

## Despliegue automático desde `main`

El servidor está en la red local y GitHub no puede entrar a él, así que el despliegue es *pull*: un timer systemd corre `servidor/scripts/autodeploy.sh` cada 5 minutos y:

1. Hace `git fetch` de `origin/main`. Si no hay nada nuevo, termina.
2. Espera a que el CI (GitHub Actions) de ese commit termine **en verde**. Si falló o sigue corriendo, no despliega y vuelve a mirar en la siguiente pasada.
3. Hace un backup de MySQL (`backup_db.sh`) antes de tocar nada.
4. `git merge --ff-only` + `docker compose -f docker-compose.prod.yml up -d --build`.
5. Espera a que el contenedor `servidor` quede `healthy`. Si no, vuelve al commit anterior, reconstruye y anota el commit fallido en `.autodeploy/ultimo_fallido` para no reintentarlo en bucle (se reintenta cuando llega otro commit a `main` o al borrar ese archivo).

Instalación (una vez, en el checkout de producción, que tiene que estar en `main`, con el usuario dueño del repo, miembro del grupo `docker`):

```bash
git switch main
./servidor/scripts/instalar_autodeploy.sh          # intervalo opcional: ... 10min
```

| Para | Comando |
|---|---|
| Ver lo que hizo | `journalctl -u biblioteca-autodeploy -f` |
| Forzar una revisión ya | `sudo systemctl start biblioteca-autodeploy` |
| Pausar los despliegues | `sudo systemctl stop biblioteca-autodeploy.timer` |
| Desinstalar | `./servidor/scripts/instalar_autodeploy.sh --desinstalar` |

Configuración opcional en `/etc/biblioteca-autodeploy.env` (`DEPLOY_BRANCH`, `REQUIRE_CI`, `GITHUB_TOKEN`, `HEALTH_TIMEOUT`, `BACKUP_DIR`). Sin token, la API pública de GitHub permite 60 consultas por hora, suficiente para un timer de 5 minutos.

`main` está protegida en GitHub: solo se actualiza con un pull request que pase todos los checks del CI, sin force-push ni borrado. El flujo es `rama → PR a dev → PR de dev a main`, y lo que entra a `main` se despliega solo.

## Checklist de seguridad antes de producción

- [ ] `SECRET_KEY` rellena con un valor fuerte y aleatorio (no vacía).
- [ ] Cada PC tiene su propia API key generada desde el panel (pestaña "PCs" → "Generar API key") en vez de depender de `KIOSK_API_KEY`; esta última solo debería estar rellena mientras dure la migración de PCs existentes.
- [ ] `ADMIN_PASS_HASH` propio (no el de ejemplo — el servidor lo rechaza igual, pero conviene no depender de eso).
- [ ] Desplegado con `docker-compose.prod.yml`, no con el de desarrollo (evita `--reload` y exponer el puerto de MySQL). El de producción además corre `servidor` con el sistema de archivos de solo lectura, sin capabilities de Linux y con `no-new-privileges`; el de desarrollo publica la API solo en `127.0.0.1`.
- [ ] `SERVER_BIND_IP` fijada a la IP de la interfaz de la LAN de los kioscos, y comprobado desde una red que no debería tener acceso (p. ej. Wi-Fi de invitados) que el puerto `8000` no responde. No confiar solo en UFW/firewalld para eso: Docker se los salta con sus propias reglas de iptables. Si hace falta filtrar además por IP de origen dentro de esa LAN, usar la cadena `DOCKER-USER` de iptables.
- [ ] `CORS_ORIGINS` configurado solo si el panel se sirve desde un origen distinto a la API (no es necesario por defecto).
- [ ] `TLS_CERT_PATH`/`TLS_KEY_PATH` configuradas (ver sección **TLS**) y `ca.pem` distribuido a los 16 kioscos — si se decide operar sin TLS a propósito, confirmar que cada `config.ini` tiene `permitir_http_inseguro = true` fijado conscientemente, no por omisión.
- [ ] Si se expone fuera de la red local, hacerlo vía túnel Cloudflare (`cloudflared/`) en lugar de abrir puertos directamente, con `BEHIND_HTTPS_PROXY=true` para que la cookie de sesión del panel lleve `Secure` y se envíe HSTS, y `TRUSTED_PROXIES` con la IP del túnel (ver tabla de variables) para que el bloqueo de login sea por cliente y no por túnel.
- [ ] `backup_db.sh` agendado en cron en la PC maestra (ver sección **Backups de MySQL**) y probado al menos una vez `restore_db.sh` contra una base de prueba.
- [ ] `ENABLE_API_DOCS` sin fijar (o en `false`) — `/docs`/`/redoc`/`/openapi.json` quedan deshabilitados.
- [ ] Una sola réplica del servicio `servidor` (los `docker-compose*.yml` de este repo no definen `deploy.replicas`, así que por defecto ya es una — solo aplica si en algún momento se orquesta distinto, p. ej. Swarm/Kubernetes). Dentro del contenedor, `docker-entrypoint.sh` ya aborta el arranque si `UVICORN_WORKERS` viene fijada en algo distinto de `1`: el rate limiting de `/auth/login` y las ventanas de lecturas/escrituras de kiosko (`servidor/routers/auth.py`) se llevan en memoria de un solo proceso, no en un almacén compartido.

## Cómo se conectan el servidor y las PCs (kioscos)

Este servidor es la mitad "PC maestra": corre en **una sola PC** de la sala (o una máquina/VM dedicada), y cada una de las PCs de la sala corre `biblioteca_cliente` como kiosko, hablándole a este servidor por la red local. No hay descubrimiento automático: cada kiosko necesita saber, de antemano, la IP (o dominio) de la PC maestra, configurada a mano una vez en `setup.py`/`config.ini` de esa PC.

- **Transporte**: HTTP(S) sobre el puerto `8000` (el que publica `docker-compose*.yml`). El cliente (`cliente/network/`) es un consumidor REST/JSON normal (`requests`), no hay WebSockets ni un protocolo propio.
- **Red**: todas las PCs deben estar en la misma LAN que la PC maestra (o alcanzarla por VPN/túnel) y el puerto `8000` debe estar publicado en la IP de la PC maestra en esa LAN (`SERVER_BIND_IP`, ver tabla de variables). Ojo: el firewall del host (UFW/firewalld) no controla los puertos que publica Docker, así que no sirve para restringirlo; para filtrar por origen, usar la cadena `DOCKER-USER` de iptables — no hace falta abrir nada hacia internet salvo que se use el túnel Cloudflare opcional para el panel.
- **Identidad de cada PC**: cada kiosko tiene un `PC_ID` (UUID4, generado una vez por `setup.py` en `.pc_id`) que lo identifica de forma estable ante el servidor, independiente de hostname/MAC/IP (que pueden cambiar).
- **Autenticación kiosko→servidor**: cada request del kiosko (`POST /sync`, `POST /estado`, `POST/GET/PUT /estudiantes`, `POST /pcs/{id}/hardware`) manda dos headers: `X-PC-Id` (el UUID de esa PC) y `X-Kiosk-Key` (su API key). El servidor valida la key contra el hash guardado en `pcs.api_key_hash` para ese `pc_id` exacto (`require_kiosk_or_admin` + `verificar_pc_id` en `servidor/routers/auth.py`) — una PC no puede autenticarse con el `PC_ID` de otra, ni usar la key de otra. La key se genera **desde el panel admin** (pestaña "PCs" → "Generar API key", requiere el `PC_ID` que `setup.py` mostró en esa PC) y se ve una única vez.
- **Autenticación admin→servidor**: distinta de la anterior. El panel web usa login usuario/contraseña (`POST /auth/login`) y un JWT guardado en cookie `HttpOnly`, no la API key de ninguna PC.
- **Cifrado en tránsito (TLS)**: opcional pero fuertemente recomendado — sin él, la PII de estudiantes y `X-Kiosk-Key` viajan en texto plano por la LAN. Como la PC maestra normalmente solo tiene IP interna (sin dominio público), se usa una CA interna propia generada con `servidor/scripts/generar_ca.sh` en vez de una CA pública — ver sección **TLS** arriba. El certificado de la CA (`ca.pem`) es lo único que hay que distribuir a cada kiosko.
- **Offline-first**: si la red cae, el kiosko sigue funcionando (login/registro contra su caché SQLite local, sesión con temporizador local) y acumula sesiones/cambios pendientes; los reintenta solo cuando `hay_conexion()` vuelve a dar `True`, sin intervención manual.

## Orden de despliegue del sistema completo (paso a paso)

### Fase 1 — PC maestra (este servidor)

1. Elegir qué máquina de la sala (o servidor/VM dedicado) hará de PC maestra y anotar su **IP en la LAN** (`ip a` / `ipconfig`) — todas las PCs hijas se configurarán apuntando a esa IP.
2. Instalar Docker + Docker Compose en esa máquina si no los tiene.
3. Clonar/copiar este repo (`biblioteca_servidor`) ahí y seguir la sección **Opción recomendada: Docker Compose** de arriba: `.env`, `SECRET_KEY`, `ADMIN_PASS_HASH` propio, `SERVER_BIND_IP` con la IP anotada en el paso 1, `KIOSK_API_KEY` opcional.
4. Decidir si se usará TLS (recomendado). Si sí: correr `servidor/scripts/generar_ca.sh <IP-de-la-PC-maestra>` **ahora**, antes de configurar las PCs hijas, y completar `TLS_CERT_PATH`/`TLS_KEY_PATH` en el `.env` — ver sección **TLS** arriba.
5. Levantar con `docker compose -f docker-compose.prod.yml up -d --build`.
6. Verificar que responde: `curl http://<IP-PC-maestra>:8000/health` (o `curl -k https://<IP>:8000/health` con TLS) desde otra PC de la misma LAN — si no responde, revisar que `SERVER_BIND_IP` sea la IP correcta de esa interfaz (`docker compose -f docker-compose.prod.yml port servidor 8000`) antes de seguir.
7. Entrar al panel (`http://<IP-PC-maestra>:8000/`, o `https://` con TLS), iniciar sesión con `ADMIN_USER`/la contraseña usada para generar `ADMIN_PASS_HASH`, y cambiarla desde el panel (botón "Cambiar contraseña").

### Fase 2 — cada PC hija (kiosko)

Repetir esto en **cada una** de las PCs de la sala (empezar con 2-3 antes de hacerlo en todas):

1. Copiar el repo `biblioteca_cliente` a la PC.
2. Si se usa TLS: copiar el `ca.pem` generado en la Fase 1 (paso 4) a `cliente/ca.pem` en esta PC.
3. Instalar dependencias e iniciar el asistente:
   ```bash
   cd cliente
   pip install -r requirements.txt   # o --break-system-packages si PEP 668
   python setup.py
   ```
4. En el asistente: nombre de la PC, URL del servidor (`https://<IP-PC-maestra>:8000` o `http://` solo si es a propósito), ruta al `ca.pem` copiado en el paso 2 si aplica.
5. `setup.py` genera y muestra el `PC_ID` de esta PC — **antes de continuar el asistente**, ir al panel de la PC maestra (pestaña "PCs" → "Generar API key") con ese `PC_ID` y copiar la key generada de vuelta al asistente cuando la pida (se ve una sola vez).
6. Definir el PIN de administrador del kiosko cuando se pida.
7. Aceptar instalar el autostart (`.desktop` +, recomendado, servicio `systemd`) cuando `setup.py` lo ofrezca.
8. (Producción) aplicar el bloqueo de escritorio a nivel de sistema si el compositor es GNOME — ver `docs/desarrollo/despliegue.md` de `biblioteca_cliente`, sección **Bloqueo de escritorio para producción**.

### Fase 3 — verificación y rollout

1. Con 2-3 PCs configuradas, en el panel de la PC maestra confirmar: en la pestaña "PCs", que cada una aparece como "Disponible" (heartbeat de estado llegando), con specs y horas en la tabla de mantenimiento (heartbeat de hardware) y la API key "Configurada"; en la pestaña "Sesiones", que el contador de "PCs activas" las incluye y que una sesión de prueba (login con un carnet de prueba) aparece en curso y, al cerrarla, con hora de fin.
2. Recién con eso confirmado, repetir la Fase 2 en el resto de las PCs de la sala.
3. (Opcional) exponer el panel fuera de la LAN vía túnel Cloudflare (`cloudflared/`, no incluido en este repo) en vez de abrir puertos hacia internet.
4. Agendar en cron de la PC maestra `backup_db.sh` (ver sección **Backups de MySQL**) y, si hay TLS, `verificar_vencimiento_cert.sh` (ver sección **TLS**).
5. Repasar el **Checklist de seguridad antes de producción** de arriba.

Guía de instalación del cliente con más detalle: ver `biblioteca_cliente/docs/desarrollo/despliegue.md`.
