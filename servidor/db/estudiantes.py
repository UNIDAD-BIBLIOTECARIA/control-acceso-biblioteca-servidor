import re

import pymysql
import tiempo
from pymysql.constants import ER

from .connection import conexion


class CarnetYaRegistrado(Exception):
    pass


class EstudianteNoEncontrado(Exception):
    pass


class TieneSesionesRegistradas(Exception):
    pass


def _normalizar_fecha_nacimiento(valor):
    """Solo se captura el año de nacimiento. Cualquier valor que no traiga
    un año de 4 dígitos dentro del rango de la columna YEAR (1901-2155) se
    guarda como NULL en vez de dejar que MySQL truene con DataError."""
    if valor is None:
        return None
    match = re.match(r"(\d{4})", str(valor))
    if not match:
        return None
    anio = int(match.group(1))
    if not (1901 <= anio <= 2155):
        return None
    return anio


def crear(est):
    """Inserta directamente y deja que la clave primaria detecte el duplicado: comprobar antes
    con un SELECT dejaba una ventana en la que dos altas simultáneas del mismo carnet pasaban
    la comprobación y la segunda terminaba en un 500 en vez de un 409."""
    fecha_reg = est.fecha_registro or tiempo.hoy().isoformat()
    with conexion() as conn:
        try:
            conn.execute("""
                INSERT INTO estudiantes (carnet, nombre, fecha_nacimiento, carrera, facultad, sexo, fecha_registro)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (est.carnet, est.nombre, _normalizar_fecha_nacimiento(est.fecha_nacimiento), est.carrera, est.facultad, est.sexo, fecha_reg))
        except pymysql.err.IntegrityError as e:
            if e.args and e.args[0] == ER.DUP_ENTRY:
                raise CarnetYaRegistrado() from None
            raise
        conn.commit()


def listar():
    with conexion() as conn:
        rows = conn.execute("SELECT * FROM estudiantes ORDER BY nombre IS NULL, nombre").fetchall()
        return [dict(r) for r in rows]


def obtener(carnet):
    with conexion() as conn:
        row = conn.execute("SELECT * FROM estudiantes WHERE carnet = %s", (carnet,)).fetchone()
        if not row:
            raise EstudianteNoEncontrado()
        return dict(row)


def actualizar(carnet, est):
    with conexion() as conn:
        cursor = conn.execute("""
            UPDATE estudiantes
            SET nombre=%s, fecha_nacimiento=%s, carrera=%s, facultad=%s, sexo=%s
            WHERE carnet=%s
        """, (est.nombre, _normalizar_fecha_nacimiento(est.fecha_nacimiento), est.carrera, est.facultad, est.sexo, carnet))
        # MySQL cuenta las filas *cambiadas*, no las encontradas: guardar una ficha sin
        # cambios también da 0. Solo en ese caso se mira si el carnet existe.
        if cursor.rowcount == 0 and not conn.execute(
            "SELECT 1 FROM estudiantes WHERE carnet = %s", (carnet,)
        ).fetchone():
            raise EstudianteNoEncontrado()
        conn.commit()


def eliminar(carnet):
    with conexion() as conn:
        try:
            cursor = conn.execute("DELETE FROM estudiantes WHERE carnet = %s", (carnet,))
        except pymysql.err.IntegrityError:
            # La FK de `sesiones` impide borrar a quien tiene historial.
            raise TieneSesionesRegistradas() from None
        if cursor.rowcount == 0:
            raise EstudianteNoEncontrado()
        conn.commit()


def asegurar_desde_sesion(conn, carnet, nombre, carrera, facultad, sexo, fecha_nacimiento, fecha_registro):
    """Crea el estudiante si todavía no existe, para que la sesión cumpla la FK.
    Nunca modifica una ficha existente: /sync y /estado aceptan cientos de
    carnets por minuto con la key de un kiosko, así que si pudieran editar
    datos, una key filtrada bastaría para reescribir en masa a toda la
    población estudiantil. Editar es trabajo de PUT /estudiantes/{carnet},
    que tiene rate limit por request.

    Se usa `ON DUPLICATE KEY UPDATE carnet = carnet` en vez de INSERT IGNORE
    para no convertir en warnings otros errores (datos truncados, etc.). El
    rowcount del cursor queda en 1 si se creó la ficha y en 0 si ya existía."""
    conn.execute("""
        INSERT INTO estudiantes (carnet, nombre, carrera, facultad, sexo, fecha_nacimiento, fecha_registro)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE carnet = carnet
    """, (carnet, nombre, carrera, facultad, sexo, _normalizar_fecha_nacimiento(fecha_nacimiento), fecha_registro))
