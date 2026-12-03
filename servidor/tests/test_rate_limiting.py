"""Tests del rate limiting: la clase `VentanaDeslizante` (`rate_limit.py`) por sí sola y sus
tres usos — el bloqueo de intentos fallidos de `POST /auth/login` (por IP) y
`limitar_lecturas_estudiante` / `limitar_escrituras_kiosko` de `deps.py` (por credencial de
kiosko, con IP como respaldo solo si no hay credencial). Se llaman directamente como funciones
de Python, sin base de datos real ni TestClient — los contadores se limpian entre tests vía el
fixture autouse de conftest.py."""

import deps
import pytest
import rate_limit
from _helpers import make_request
from db import admins as db_admins
from fastapi import HTTPException, Response
from models import LoginRequest
from rate_limit import VentanaDeslizante
from routers import auth
from seguridad import passwords


class _Reloj:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


# --- VentanaDeslizante ------------------------------------------------------

def test_ventana_deja_pasar_hasta_el_maximo_y_despues_rechaza():
    v = VentanaDeslizante(3, ventana_s=60, reloj=_Reloj())
    assert [v.consumir("a") for _ in range(3)] == [None, None, None]
    assert v.consumir("a") == 60


def test_ventana_se_libera_cuando_el_evento_mas_viejo_sale():
    reloj = _Reloj()
    v = VentanaDeslizante(2, ventana_s=60, reloj=reloj)
    v.consumir("a")
    reloj.t += 30
    v.consumir("a")
    assert v.consumir("a") == 30
    reloj.t += 30  # el primero cumple 60 s y sale de la ventana
    assert v.consumir("a") is None
    assert v.consumir("a") is not None


def test_ventana_no_mezcla_claves():
    v = VentanaDeslizante(1, reloj=_Reloj())
    assert v.consumir("a") is None
    assert v.consumir("a") is not None
    assert v.consumir("b") is None


def test_registrar_por_encima_del_maximo_alarga_la_espera():
    reloj = _Reloj()
    v = VentanaDeslizante(2, ventana_s=60, reloj=reloj)
    v.registrar("a")
    reloj.t += 10
    assert v.registrar("a", 3) == 4
    # Sin el cobro, el evento de t=0 saldría en 50 s y liberaría la clave. Con 4
    # eventos y máximo 2 tienen que salir 3, y los cobrados en t=10 salen en 60 s.
    assert v.segundos_restantes("a") == 60


def test_con_bloqueo_la_clave_queda_bloqueada_desde_el_ultimo_evento():
    reloj = _Reloj()
    v = VentanaDeslizante(3, ventana_s=900, bloqueo_s=900, reloj=reloj)
    v.registrar("ip")
    reloj.t += 800
    v.registrar("ip")
    v.registrar("ip")
    # Sin bloqueo, el primer evento saldría de la ventana en 100 s; con bloqueo
    # la espera completa corre desde el tercer fallo.
    assert v.segundos_restantes("ip") == 900
    reloj.t += 899
    assert v.segundos_restantes("ip") == 1
    reloj.t += 1
    assert v.segundos_restantes("ip") is None
    # Y vuelve a empezar desde cero.
    assert v.registrar("ip") == 1


def test_segundos_restantes_no_registra_nada():
    v = VentanaDeslizante(1, reloj=_Reloj())
    for _ in range(5):
        assert v.segundos_restantes("a") is None
    assert "a" not in v


def test_purgar_libera_claves_viejas_y_conserva_bloqueos_vigentes():
    reloj = _Reloj()
    v = VentanaDeslizante(2, ventana_s=60, bloqueo_s=600, reloj=reloj)
    v.registrar("vieja")
    v.registrar("bloqueada", 2)
    reloj.t += 61
    v.purgar()
    assert "vieja" not in v
    assert "bloqueada" in v
    reloj.t += 600
    v.purgar()
    assert "bloqueada" not in v


def test_limpiar_olvida_eventos_y_bloqueo():
    v = VentanaDeslizante(1, bloqueo_s=600, reloj=_Reloj())
    v.registrar("a")
    assert v.segundos_restantes("a") is not None
    v.limpiar("a")
    assert v.segundos_restantes("a") is None


def test_ventana_no_deja_pasar_de_mas_con_requests_concurrentes():
    # Sin el lock, varios hilos leían la misma ventana antes de que ninguno
    # agregara su marca de tiempo y el límite dejaba pasar más requests.
    from concurrent.futures import ThreadPoolExecutor

    v = VentanaDeslizante(5)
    with ThreadPoolExecutor(max_workers=16) as pool:
        aceptados = sum(r is None for r in pool.map(lambda _: v.consumir("PC-01"), range(50)))
    assert aceptados == 5


# --- POST /auth/login: bloqueo por IP tras demasiados fallos -------------

def test_login_bloquea_ip_tras_max_intentos_fallidos(monkeypatch):
    monkeypatch.setattr(db_admins, "obtener_hash", lambda username: None)
    req = LoginRequest(username="nadie", password="x")

    for _ in range(auth.LOGIN_MAX_INTENTOS):
        with pytest.raises(HTTPException) as exc:
            auth.login(req, make_request(ip="203.0.113.1"), Response())
        assert exc.value.status_code == 401

    # El siguiente intento, aunque las credenciales fueran correctas, ni
    # siquiera llega a verificarse: la IP ya está bloqueada.
    with pytest.raises(HTTPException) as exc:
        auth.login(req, make_request(ip="203.0.113.1"), Response())
    assert exc.value.status_code == 429
    assert "Retry-After" in exc.value.headers


def test_login_no_bloquea_una_ip_por_los_fallos_de_otra(monkeypatch):
    monkeypatch.setattr(db_admins, "obtener_hash", lambda username: None)
    req = LoginRequest(username="nadie", password="x")

    for _ in range(auth.LOGIN_MAX_INTENTOS):
        with pytest.raises(HTTPException):
            auth.login(req, make_request(ip="203.0.113.1"), Response())

    # Otra IP sigue pudiendo intentar (401 por credenciales, no 429 por bloqueo).
    with pytest.raises(HTTPException) as exc:
        auth.login(req, make_request(ip="203.0.113.2"), Response())
    assert exc.value.status_code == 401


def test_login_resetea_el_contador_tras_un_intento_exitoso(monkeypatch):
    hash_real = passwords.generar_hash("clave-correcta")
    monkeypatch.setattr(db_admins, "obtener_hash", lambda username: hash_real)
    ip = "203.0.113.3"

    for _ in range(auth.LOGIN_MAX_INTENTOS - 1):
        with pytest.raises(HTTPException) as exc:
            auth.login(LoginRequest(username="admin", password="incorrecta"), make_request(ip=ip), Response())
        assert exc.value.status_code == 401

    # Un login correcto limpia el contador de esa IP...
    auth.login(LoginRequest(username="admin", password="clave-correcta"), make_request(ip=ip), Response())
    assert ip not in auth.intentos_login

    # ...así que hace falta agotar el máximo completo otra vez para bloquearla
    # (si el contador no se hubiera limpiado, un solo fallo más bastaría).
    for _ in range(auth.LOGIN_MAX_INTENTOS - 1):
        with pytest.raises(HTTPException) as exc:
            auth.login(LoginRequest(username="admin", password="incorrecta"), make_request(ip=ip), Response())
        assert exc.value.status_code == 401
    assert ip in auth.intentos_login


# --- client_ip -------------------------------------------------------------

_PROXY = "127.0.0.1"


def test_client_ip_ignora_xff_si_la_conexion_no_viene_de_un_proxy_de_confianza(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRUSTED_PROXIES", {_PROXY})
    request = make_request(ip="203.0.113.5", headers={"X-Forwarded-For": "198.51.100.1"})
    assert rate_limit.client_ip(request) == "203.0.113.5"


def test_client_ip_usa_la_ip_que_anade_el_proxy_y_no_la_que_manda_el_cliente(monkeypatch):
    # El proxy añade la IP real al final de un X-Forwarded-For que ya trae el
    # cliente: el primer valor es falsificable, el último es el fiable.
    monkeypatch.setattr(rate_limit, "TRUSTED_PROXIES", {_PROXY})
    request = make_request(ip=_PROXY, headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.7"})
    assert rate_limit.client_ip(request) == "198.51.100.7"


def test_client_ip_salta_varios_proxies_de_confianza_encadenados(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRUSTED_PROXIES", {_PROXY, "10.0.0.2"})
    request = make_request(ip=_PROXY, headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.7, 10.0.0.2"})
    assert rate_limit.client_ip(request) == "198.51.100.7"


def test_client_ip_sin_xff_usa_la_ip_del_proxy(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRUSTED_PROXIES", {_PROXY})
    assert rate_limit.client_ip(make_request(ip=_PROXY)) == _PROXY


def test_login_no_se_esquiva_cambiando_x_forwarded_for_en_cada_intento(monkeypatch):
    monkeypatch.setattr(rate_limit, "TRUSTED_PROXIES", {_PROXY})
    monkeypatch.setattr(db_admins, "obtener_hash", lambda username: None)
    req = LoginRequest(username="nadie", password="x")
    ip_real = "198.51.100.20"
    for i in range(auth.LOGIN_MAX_INTENTOS):
        request = make_request(ip=_PROXY, headers={"X-Forwarded-For": f"1.2.3.{i}, {ip_real}"})
        with pytest.raises(HTTPException) as exc:
            auth.login(req, request, Response())
        assert exc.value.status_code == 401

    request = make_request(ip=_PROXY, headers={"X-Forwarded-For": f"1.2.3.99, {ip_real}"})
    with pytest.raises(HTTPException) as exc:
        auth.login(req, request, Response())
    assert exc.value.status_code == 429


# --- limitar_lecturas_estudiante / limitar_escrituras_kiosko -------------
#
# Las dos son la misma `VentanaDeslizante` con otro máximo, así que se prueban
# con el mismo helper parametrizado por la función y su ventana.

_LIMITADORES = [
    (deps.limitar_lecturas_estudiante, deps.lecturas_estudiante),
    (deps.limitar_escrituras_kiosko, deps.escrituras_kiosko),
]


@pytest.mark.parametrize("limitador,ventana", _LIMITADORES)
def test_limitador_exime_al_admin_sin_tocar_los_contadores(limitador, ventana):
    actor = {"role": "admin", "sub": "admin"}
    request = make_request()
    for _ in range(ventana.max_eventos + 5):
        assert limitador(request, actor) is actor
    assert "admin" not in ventana
    assert request.client.host not in ventana


@pytest.mark.parametrize("limitador,ventana", _LIMITADORES)
def test_limitador_bloquea_al_superar_el_maximo_por_minuto(limitador, ventana):
    actor = {"role": "kiosk", "sub": "PC-01", "pc_id": "PC-01"}
    for _ in range(ventana.max_eventos):
        limitador(make_request(), actor)
    with pytest.raises(HTTPException) as exc:
        limitador(make_request(), actor)
    assert exc.value.status_code == 429
    assert "Retry-After" in exc.value.headers


@pytest.mark.parametrize("limitador,ventana", _LIMITADORES)
def test_limitador_cuenta_por_credencial_y_no_por_ip(limitador, ventana):
    # Misma credencial, una IP distinta en cada llamada: si el límite fuera
    # por IP, ninguna llamada individual se acercaría al máximo. Como es por
    # credencial, las llamadas se acumulan igual y la próxima excede el límite.
    actor = {"role": "kiosk", "sub": "PC-02", "pc_id": "PC-02"}
    for i in range(ventana.max_eventos):
        limitador(make_request(ip=f"203.0.113.{i % 250}"), actor)
    with pytest.raises(HTTPException):
        limitador(make_request(ip="198.51.100.77"), actor)


@pytest.mark.parametrize("limitador,ventana", _LIMITADORES)
def test_limitador_sin_credencial_cae_a_ip_y_no_mezcla_ips_distintas(limitador, ventana):
    # Si el actor no trae "sub" identificable (caso borde, no debería pasar en
    # producción con require_kiosk_or_admin), el límite cae a la IP como
    # respaldo — dos IPs distintas no comparten contador.
    actor_sin_sub = {"role": "kiosk"}
    ip_a = "203.0.113.30"
    ip_b = "203.0.113.31"
    for _ in range(ventana.max_eventos):
        limitador(make_request(ip=ip_a), actor_sin_sub)
    with pytest.raises(HTTPException):
        limitador(make_request(ip=ip_a), actor_sin_sub)
    # ip_b todavía no gastó nada de su propio límite.
    limitador(make_request(ip=ip_b), actor_sin_sub)


def test_cobrar_escrituras_suma_a_la_ventana_del_limitador():
    actor = {"role": "kiosk", "sub": "PC-03", "pc_id": "PC-03"}
    deps.cobrar_escrituras_kiosko(make_request(), actor, deps.escrituras_kiosko.max_eventos)
    with pytest.raises(HTTPException) as exc:
        deps.limitar_escrituras_kiosko(make_request(), actor)
    assert exc.value.status_code == 429
