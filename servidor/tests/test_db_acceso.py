"""Tests del pool de `db/connection.py::conexion()` y de las escrituras de `db/estudiantes.py`
que confían en la clave primaria y en `rowcount` en vez de verificar antes con un SELECT. Sin
MySQL real: las conexiones son dobles de prueba."""

import queue
from contextlib import contextmanager
from types import SimpleNamespace

import pymysql
import pytest
from db import connection
from db import estudiantes as db_estudiantes
from pymysql.constants import ER

# --- pool -------------------------------------------------------------------


class _ConexionFalsa:
    def __init__(self, ping_falla=False, rollback_falla=False):
        self.ping_falla = ping_falla
        self.rollback_falla = rollback_falla
        self.rollbacks = 0
        self.cerrada = False

    def ping(self):
        if self.ping_falla:
            raise pymysql.err.OperationalError(2006, "MySQL server has gone away")

    def rollback(self):
        if self.rollback_falla:
            raise pymysql.err.OperationalError(2013, "Lost connection")
        self.rollbacks += 1

    def close(self):
        self.cerrada = True


@pytest.fixture
def abiertas(monkeypatch):
    """Pool vacío para el test y `get_connection` que registra cada conexión que abre."""
    monkeypatch.setattr(connection, "_pool", queue.LifoQueue(maxsize=2))
    creadas = []

    def abrir():
        c = _ConexionFalsa()
        creadas.append(c)
        return c

    monkeypatch.setattr(connection, "get_connection", abrir)
    return creadas


def test_varias_consultas_seguidas_reutilizan_una_sola_conexion(abiertas):
    for _ in range(3):
        with connection.conexion():
            pass
    assert len(abiertas) == 1
    # Cada devolución hace rollback para no arrastrar el snapshot de la transacción.
    assert abiertas[0].rollbacks == 3


def test_conexiones_simultaneas_por_encima_del_pool_se_cierran_al_devolverlas(abiertas):
    with connection.conexion(), connection.conexion(), connection.conexion():
        pass
    assert len(abiertas) == 3
    assert sum(c.cerrada for c in abiertas) == 1
    assert connection._pool.qsize() == 2


def test_conexion_caida_en_el_pool_se_reemplaza(abiertas):
    with connection.conexion():
        pass
    vieja = abiertas[0]
    vieja.ping_falla = True
    with connection.conexion() as conn:
        assert conn is not vieja
    assert vieja.cerrada
    assert len(abiertas) == 2


def test_conexion_que_no_acepta_rollback_no_vuelve_al_pool(abiertas):
    with pytest.raises(RuntimeError), connection.conexion() as conn:
        conn.rollback_falla = True
        raise RuntimeError("la consulta falló")
    assert abiertas[0].cerrada
    assert connection._pool.empty()


def test_cerrar_pool_cierra_las_conexiones_guardadas(abiertas):
    with connection.conexion(), connection.conexion():
        pass
    connection.cerrar_pool()
    assert all(c.cerrada for c in abiertas)
    assert connection._pool.empty()


# --- estudiantes: sin SELECT previo -------------------------------------------


class _ConnEstudiantes:
    """Responde a cada `execute` con lo que dicte `respuesta(sql)`: una excepción que lanzar o
    un cursor con `rowcount`/`fetchone`."""

    def __init__(self, respuesta):
        self.respuesta = respuesta
        self.sql = []
        self.commits = 0

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        r = self.respuesta(self.sql[-1])
        if isinstance(r, Exception):
            raise r
        return r

    def commit(self):
        self.commits += 1


def _cursor(rowcount=0, fila=None):
    return SimpleNamespace(rowcount=rowcount, fetchone=lambda: fila)


@pytest.fixture
def usar_conn(monkeypatch):
    def instalar(respuesta):
        conn = _ConnEstudiantes(respuesta)

        @contextmanager
        def conexion():
            yield conn

        monkeypatch.setattr(db_estudiantes, "conexion", conexion)
        return conn
    return instalar


_EST = SimpleNamespace(
    carnet="AB12345", nombre="Ana", fecha_nacimiento="2001", carrera="X", facultad="Y",
    sexo="F", fecha_registro="2026-12-03",
)


def test_crear_inserta_sin_select_previo(usar_conn):
    conn = usar_conn(lambda sql: _cursor(1))
    db_estudiantes.crear(_EST)
    assert len(conn.sql) == 1 and conn.sql[0].startswith("INSERT")
    assert conn.commits == 1


def test_crear_duplicado_por_clave_primaria_da_carnet_ya_registrado(usar_conn):
    usar_conn(lambda sql: pymysql.err.IntegrityError(ER.DUP_ENTRY, "Duplicate entry"))
    with pytest.raises(db_estudiantes.CarnetYaRegistrado):
        db_estudiantes.crear(_EST)


def test_crear_no_disfraza_otros_errores_de_integridad(usar_conn):
    usar_conn(lambda sql: pymysql.err.IntegrityError(ER.BAD_NULL_ERROR, "Column cannot be null"))
    with pytest.raises(pymysql.err.IntegrityError):
        db_estudiantes.crear(_EST)


def test_actualizar_con_cambios_no_consulta_existencia(usar_conn):
    conn = usar_conn(lambda sql: _cursor(1))
    db_estudiantes.actualizar("AB12345", _EST)
    assert len(conn.sql) == 1 and conn.sql[0].startswith("UPDATE")
    assert conn.commits == 1


def test_actualizar_sin_cambios_en_un_carnet_existente_no_es_404(usar_conn):
    # MySQL devuelve rowcount 0 si los valores no cambiaron.
    conn = usar_conn(lambda sql: _cursor(0, fila={"1": 1}))
    db_estudiantes.actualizar("AB12345", _EST)
    assert conn.commits == 1


def test_actualizar_carnet_inexistente(usar_conn):
    usar_conn(lambda sql: _cursor(0, fila=None))
    with pytest.raises(db_estudiantes.EstudianteNoEncontrado):
        db_estudiantes.actualizar("ZZ99999", _EST)


def test_eliminar_borra_sin_select_previo(usar_conn):
    conn = usar_conn(lambda sql: _cursor(1))
    db_estudiantes.eliminar("AB12345")
    assert len(conn.sql) == 1 and conn.sql[0].startswith("DELETE")
    assert conn.commits == 1


def test_eliminar_carnet_inexistente(usar_conn):
    conn = usar_conn(lambda sql: _cursor(0))
    with pytest.raises(db_estudiantes.EstudianteNoEncontrado):
        db_estudiantes.eliminar("ZZ99999")
    assert conn.commits == 0


def test_eliminar_con_sesiones_registradas(usar_conn):
    usar_conn(lambda sql: pymysql.err.IntegrityError(ER.ROW_IS_REFERENCED_2, "foreign key constraint fails"))
    with pytest.raises(db_estudiantes.TieneSesionesRegistradas):
        db_estudiantes.eliminar("AB12345")
