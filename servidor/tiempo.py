"""Única fuente de la hora del servidor.

Los datos del negocio (sesiones, heartbeats de PCs, mantenimiento, fechas de
registro, reportes por día) se guardan en hora de El Salvador, la misma que
mandan los kioscos (`core/tiempo.py` del cliente): los reportes agrupan por la
fecha local de la biblioteca, y en UTC una sesión de las 18:30 caería en el
día siguiente.

La zona se fija acá de forma explícita, sin depender del `TZ` del contenedor
ni del `time_zone` del servidor de MySQL: `db/connection.py` fija también la
zona de cada conexión con `MYSQL_TIME_ZONE`, para que `NOW()` y las columnas
DATETIME queden en el mismo reloj que `ahora()`.

Lo de autenticación (cambio de contraseña, tokens revocados, migraciones) se
guarda en UTC con `ahora_utc()`, porque se compara con el `iat`/`exp` de los
JWT, que son UTC por definición. Nunca se compara contra `NOW()`.
"""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

ZONA = ZoneInfo("America/El_Salvador")

# El Salvador no tiene horario de verano: el desfase es fijo. Se usa el
# desfase numérico y no el nombre de la zona porque MySQL solo acepta nombres
# si tiene cargadas las tablas de zonas horarias (`mysql_tzinfo_to_sql`).
MYSQL_TIME_ZONE = "-06:00"


def ahora() -> datetime:
    """Hora actual de El Salvador, sin tzinfo (las columnas DATETIME de MySQL no guardan zona)."""
    return datetime.now(ZONA).replace(tzinfo=None)


def hoy() -> date:
    """Fecha actual en El Salvador."""
    return datetime.now(ZONA).date()


def ahora_utc() -> datetime:
    """Hora actual en UTC, sin tzinfo. Solo para datos que se comparan con los JWT."""
    return datetime.now(UTC).replace(tzinfo=None)
