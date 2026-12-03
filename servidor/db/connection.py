import logging
import os
import queue
from contextlib import contextmanager

import pymysql
import pymysql.cursors
from contrasenas_publicadas import es_contrasena_publicada
from tiempo import MYSQL_TIME_ZONE

log = logging.getLogger("uvicorn.error")


def _require_env(name: str) -> str:
    """Mismo criterio que `seguridad/tokens.py` para `SECRET_KEY`: si falta la variable, el proceso
    debe fallar de forma ruidosa al arrancar en vez de conectar con una credencial adivinable."""
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(
            f"La variable de entorno {name} es obligatoria y no puede estar vacía. "
            f"Configúrala en tu .env antes de iniciar el servidor."
        )
    return value


DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_USER = _require_env("DB_USER")
DB_PASSWORD = _require_env("DB_PASSWORD")
if es_contrasena_publicada(DB_PASSWORD):
    raise RuntimeError(
        "DB_PASSWORD es una contraseña que ya se publicó en el historial del repo público y "
        "debe considerarse conocida. Fija una nueva (p. ej. `openssl rand -hex 24`) en el .env "
        "y cámbiala también en MySQL antes de iniciar el servidor."
    )
DB_NAME = os.environ.get("DB_NAME", "biblioteca")

# Ruta (dentro del contenedor) a un certificado CA para cifrar la conexión a
# MySQL. Vacío = conexión en texto plano, sin impacto mientras "db" y
# "servidor" compartan la red interna de Docker (caso por defecto de este
# repo). Solo hace falta fijarla si la base de datos se aloja fuera de esa
# red (managed DB en la nube, otra máquina): apuntarla al CA cert que dé el
# proveedor de la base de datos.
DB_SSL_CA = os.environ.get("DB_SSL_CA") or None

# Sin timeouts, PyMySQL espera indefinidamente a un MySQL colgado (no caído:
# el socket sigue abierto pero no responde) y cada request atrapado ocupa un
# hilo del threadpool de FastAPI hasta agotarlo. Con ellos, la consulta falla
# con un 500 en segundos y el hilo se libera.
DB_CONNECT_TIMEOUT = int(os.environ.get("DB_CONNECT_TIMEOUT") or 5)
DB_READ_TIMEOUT = int(os.environ.get("DB_READ_TIMEOUT") or 10)
DB_WRITE_TIMEOUT = int(os.environ.get("DB_WRITE_TIMEOUT") or 10)

# Conexiones ociosas que se guardan para reutilizar (ver `conexion()`). No es un tope: si
# hay más requests simultáneos que conexiones guardadas, se abren conexiones extra y se
# cierran al devolverlas. Con 16 kioscos y un panel, 4 alcanza de sobra.
DB_POOL_SIZE = int(os.environ.get("DB_POOL_SIZE") or 4)


class ConnectionWrapper:
    """Envuelve la conexion de pymysql para exponer conn.execute(), como sqlite3."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        cursor = self._conn.cursor()
        cursor.execute(sql, params)
        return cursor

    def executescript(self, script):
        cursor = self._conn.cursor()
        for statement in script.split(";"):
            statement = statement.strip()
            if statement:
                cursor.execute(statement)

    def cursor(self):
        return self._conn.cursor()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def ping(self):
        """Lanza excepción si la conexión ya no sirve (MySQL reiniciado, `wait_timeout`)."""
        self._conn.ping(reconnect=False)

    def close(self):
        self._conn.close()


def get_connection(connect_timeout=None, read_timeout=None, write_timeout=None):
    ssl_args = {"ssl_ca": DB_SSL_CA, "ssl_verify_cert": True} if DB_SSL_CA else {}
    conn = pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=connect_timeout or DB_CONNECT_TIMEOUT,
        read_timeout=read_timeout or DB_READ_TIMEOUT,
        write_timeout=write_timeout or DB_WRITE_TIMEOUT,
        # Zona de la sesión fija, sin depender del `time_zone` del servidor de
        # MySQL: así `NOW()` está en el mismo reloj que `tiempo.ahora()` y los
        # `hora_inicio` con desfase (`...-06:00`) se convierten a hora local.
        init_command=f"SET time_zone = '{MYSQL_TIME_ZONE}'",
        **ssl_args,
    )
    return ConnectionWrapper(conn)


def ping(timeout=2):
    """`SELECT 1` con timeouts cortos, para `/health/ready`. Lanza excepción si
    MySQL no responde a tiempo; tiene que caber dentro del `--timeout` del
    HEALTHCHECK del Dockerfile."""
    conn = get_connection(connect_timeout=timeout, read_timeout=timeout, write_timeout=timeout)
    try:
        conn.execute("SELECT 1")
    finally:
        conn.close()


# LIFO: se reutiliza primero la conexión usada más recientemente, y las que sobran quedan
# al fondo sin uso. `queue` ya es thread-safe, y cada conexión la usa un solo hilo a la vez.
_pool: queue.LifoQueue = queue.LifoQueue(maxsize=DB_POOL_SIZE)


def _tomar():
    try:
        conn = _pool.get_nowait()
    except queue.Empty:
        return get_connection()
    try:
        conn.ping()
        return conn
    except Exception:
        log.info("Conexión a MySQL del pool caída; se abre una nueva")
        _cerrar(conn)
        return get_connection()


def _devolver(conn):
    """Devuelve `conn` al pool, o la cierra si el pool está lleno o la conexión no responde.

    El `rollback()` es obligatorio: con `autocommit=False` e InnoDB en REPEATABLE READ, un
    SELECT sin commit deja abierta una transacción con su snapshot, y el siguiente request que
    tomara esta conexión leería datos viejos. También descarta lo que un bloque que lanzó
    excepción haya dejado sin confirmar."""
    try:
        conn.rollback()
    except Exception:
        _cerrar(conn)
        return
    try:
        _pool.put_nowait(conn)
    except queue.Full:
        _cerrar(conn)


def _cerrar(conn):
    try:
        conn.close()
    except Exception:  # nosec B110 - ya estaba rota; no hay nada más que hacer con ella
        pass


@contextmanager
def conexion():
    """Conexión a MySQL tomada de un pool chico, en vez de una nueva por consulta. Un request
    llama a varias funciones de `db/` (verificar el JWT, ver si el `jti` está revocado y recién
    ahí escribir), y abrir cada vez una conexión TCP con su autenticación costaba más que la
    consulta misma. Antes de entregarla se le hace un ping, para no fallar con una conexión
    que MySQL cerró mientras estaba guardada."""
    conn = _tomar()
    try:
        yield conn
    finally:
        _devolver(conn)


def cerrar_pool():
    """Cierra las conexiones guardadas (al apagar el servidor)."""
    while True:
        try:
            _cerrar(_pool.get_nowait())
        except queue.Empty:
            return
