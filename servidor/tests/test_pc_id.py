"""Tests de `verificar_pc_id` (una PC solo puede reportar sus propios
datos de estado/sesiones/hardware) y de las vías de `require_kiosk_or_admin`
que determinan qué `actor` recibe — en particular si trae o no un "pc_id"
propio, que es justo lo que `verificar_pc_id` mira. No se levanta base de
datos real: donde hace falta `db_pcs`/`db_admins`, se reemplaza (monkeypatch)
por un doble de prueba, igual que en test_auth.py."""

from datetime import datetime

import deps
import pytest
from _helpers import make_request
from db import admins as db_admins
from db import pcs as db_pcs
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from seguridad import passwords, tokens


def _bearer(token):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


# --- verificar_pc_id -------------------------------------------------------

def test_verificar_pc_id_permite_si_la_pc_coincide():
    actor = {"role": "kiosk", "pc_id": "PC-01"}
    deps.verificar_pc_id(actor, "PC-01")  # no debe lanzar


def test_verificar_pc_id_bloquea_pc_ajena():
    actor = {"role": "kiosk", "pc_id": "PC-01"}
    with pytest.raises(HTTPException) as exc:
        deps.verificar_pc_id(actor, "PC-02")
    assert exc.value.status_code == 403


def test_verificar_pc_id_no_restringe_a_un_admin():
    actor = {"role": "admin", "sub": "admin"}
    deps.verificar_pc_id(actor, "PC-cualquiera")  # no debe lanzar, no es kiosko


def test_verificar_pc_id_restringe_tambien_a_la_key_compartida(monkeypatch):
    # La KIOSK_API_KEY compartida queda atada al X-PC-Id que se envió, así que
    # tampoco puede escribir datos de otra PC.
    monkeypatch.setattr(db_pcs, "obtener_api_key_hash", lambda pc_id: None)
    monkeypatch.setattr(deps, "KIOSK_API_KEY", "compartida-legacy")
    actor = deps.require_kiosk_or_admin(
        make_request(), credentials=None, x_kiosk_key="compartida-legacy", x_pc_id="PC-02",
    )
    with pytest.raises(HTTPException) as exc:
        deps.verificar_pc_id(actor, "PC-01")
    assert exc.value.status_code == 403


# --- require_kiosk_or_admin: qué actor produce cada vía de autenticación --

def test_require_kiosk_or_admin_con_api_key_propia_de_pc_da_pc_id(monkeypatch):
    monkeypatch.setattr(db_pcs, "obtener_api_key_hash", lambda pc_id: passwords.hash_api_key("secreta-de-pc01"))
    actor = deps.require_kiosk_or_admin(
        make_request(), credentials=None, x_kiosk_key="secreta-de-pc01", x_pc_id="PC-01",
    )
    assert actor == {"sub": "PC-01", "role": "kiosk", "pc_id": "PC-01"}


def test_require_kiosk_or_admin_rechaza_api_key_de_pc_incorrecta(monkeypatch):
    monkeypatch.setattr(db_pcs, "obtener_api_key_hash", lambda pc_id: passwords.hash_api_key("secreta-de-pc01"))
    monkeypatch.setattr(deps, "KIOSK_API_KEY", "")  # sin vía de compatibilidad
    with pytest.raises(HTTPException) as exc:
        deps.require_kiosk_or_admin(make_request(), credentials=None, x_kiosk_key="otra-cosa", x_pc_id="PC-01")
    assert exc.value.status_code == 401


def test_require_kiosk_or_admin_con_key_compartida_conserva_pc_id(monkeypatch):
    monkeypatch.setattr(db_pcs, "obtener_api_key_hash", lambda pc_id: None)  # PC sin key propia
    monkeypatch.setattr(deps, "KIOSK_API_KEY", "compartida-legacy")
    actor = deps.require_kiosk_or_admin(
        make_request(), credentials=None, x_kiosk_key="compartida-legacy", x_pc_id="PC-02",
    )
    assert actor == {"sub": "PC-02", "role": "kiosk", "pc_id": "PC-02"}


def test_require_kiosk_or_admin_rechaza_key_compartida_si_la_pc_tiene_key_propia(monkeypatch):
    # Si no, revocar o rotar la key de una PC no le cortaría el acceso a quien
    # tenga la clave compartida.
    monkeypatch.setattr(db_pcs, "obtener_api_key_hash", lambda pc_id: passwords.hash_api_key("secreta-de-pc01"))
    monkeypatch.setattr(deps, "KIOSK_API_KEY", "compartida-legacy")
    with pytest.raises(HTTPException) as exc:
        deps.require_kiosk_or_admin(make_request(), credentials=None, x_kiosk_key="compartida-legacy", x_pc_id="PC-01")
    assert exc.value.status_code == 401


def test_require_kiosk_or_admin_rechaza_key_compartida_sin_pc_id(monkeypatch):
    monkeypatch.setattr(deps, "KIOSK_API_KEY", "compartida-legacy")
    with pytest.raises(HTTPException) as exc:
        deps.require_kiosk_or_admin(make_request(), credentials=None, x_kiosk_key="compartida-legacy", x_pc_id=None)
    assert exc.value.status_code == 401


def test_require_kiosk_or_admin_acepta_jwt_de_admin(monkeypatch):
    monkeypatch.setattr(db_admins, "obtener_actualizado", lambda username: datetime(2000, 1, 1))
    token = tokens.create_token({"sub": "admin", "role": "admin"})
    actor = deps.require_kiosk_or_admin(
        make_request(), credentials=_bearer(token), x_kiosk_key=None, x_pc_id=None,
    )
    assert actor["sub"] == "admin"
    assert actor["role"] == "admin"


def test_require_kiosk_or_admin_401_sin_ninguna_credencial():
    with pytest.raises(HTTPException) as exc:
        deps.require_kiosk_or_admin(make_request(), credentials=None, x_kiosk_key=None, x_pc_id=None)
    assert exc.value.status_code == 401
