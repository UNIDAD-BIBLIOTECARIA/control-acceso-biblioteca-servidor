"""JWT de admin (emisión, verificación y revocación) y la sesión del panel en cookies, con su
protección CSRF."""

import calendar
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from db import admins as db_admins
from fastapi import HTTPException, Request, Response, status


def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(
            f"La variable de entorno {name} es obligatoria y no puede estar vacía. "
            f"Configúrala en tu .env antes de iniciar el servidor."
        )
    return value


SECRET_KEY = _require_env("SECRET_KEY")
ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = int(os.environ.get("TOKEN_EXPIRE_HOURS") or 24)

# El panel se sirve por HTTPS si este proceso termina TLS él mismo (`TLS_CERT_PATH`/
# `TLS_KEY_PATH`) o si lo termina un proxy/túnel delante (`BEHIND_HTTPS_PROXY`, p. ej.
# Cloudflare Tunnel: el navegador habla HTTPS con Cloudflare pero a este proceso le llega
# HTTP plano, así que sin esta variable no habría forma de saberlo desde acá). Decide si la
# cookie de sesión del panel (`set_auth_cookies`) lleva `Secure` y si
# `SecurityHeadersMiddleware` (`main.py`) manda HSTS — sin eso, la cookie del admin viajaría
# en claro si el navegador llega a pedir `http://` al dominio público.
_TLS_PROPIO = bool(os.environ.get("TLS_CERT_PATH")) and bool(os.environ.get("TLS_KEY_PATH"))
_HTTPS_POR_PROXY = os.environ.get("BEHIND_HTTPS_PROXY", "").strip().lower() in ("1", "true", "yes")
HTTPS_ACTIVO = _TLS_PROPIO or _HTTPS_POR_PROXY

# Métodos que cambian estado: los únicos donde `verificar_csrf` exige el header
# X-CSRF-Token cuando la autenticación vino de la cookie del panel.
_METODOS_MUTANTES = {"POST", "PUT", "PATCH", "DELETE"}


def create_token(data: dict) -> str:
    payload = data.copy()
    ahora = datetime.now(UTC)
    payload["iat"] = ahora
    payload["jti"] = secrets.token_urlsafe(16)
    payload["exp"] = ahora + timedelta(hours=TOKEN_EXPIRE_HOURS)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def emitir_sesion_admin(response: Response, username: str) -> str:
    """Emite un JWT de admin con un token CSRF nuevo, lo deja en las cookies del panel y lo
    devuelve (para el cuerpo de la respuesta, que usan los clientes que no son un navegador)."""
    csrf_token = secrets.token_urlsafe(32)
    token = create_token({"sub": username, "role": "admin", "csrf": csrf_token})
    set_auth_cookies(response, token, csrf_token)
    return token


def _token_revocado(payload: dict) -> bool:
    """Un JWT de admin (`role: admin`) queda revocado si se emitió (`iat`) antes del último
    cambio de contraseña de ese usuario, o si el usuario ya no existe. Sin esto, cambiar la
    contraseña (`PUT /auth/password`) no servía para nada si el token viejo ya se había
    filtrado (XSS, malware, red sin TLS): seguía siendo válido hasta que expirara solo, sin
    importar la contraseña nueva. Compara siempre en UTC calculado en Python (ver
    `db/admins.py::actualizar_password`) para no depender de la zona horaria del servidor
    de MySQL.

    También queda revocado si su `jti` se dio de baja en `POST /auth/logout`: sin eso,
    cerrar sesión solo borraba las cookies del navegador y una copia del token (el Bearer
    de un script, o una cookie robada antes) seguía valiendo hasta su `exp`."""
    username = payload.get("sub")
    emitido = payload.get("iat")
    jti = payload.get("jti")
    if username is None or emitido is None or jti is None:
        return True
    actualizado = db_admins.obtener_actualizado(username)
    if actualizado is None:
        return True  # el admin ya no existe (o nunca existió)
    if emitido < calendar.timegm(actualizado.timetuple()):
        return True
    return db_admins.jti_revocado(jti)


def verify_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido") from None
    if payload.get("role") == "admin" and _token_revocado(payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesión cerrada o invalidada, inicia sesión de nuevo",
        )
    return payload


def revocar_token(token: str) -> None:
    """Da de baja el `jti` de `token` hasta su `exp`. Si el token no verifica (firma mala,
    ya expirado) no hay nada que revocar: tampoco lo aceptaría `verify_token`."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError:
        return
    jti, exp = payload.get("jti"), payload.get("exp")
    if payload.get("role") != "admin" or jti is None or exp is None:
        return
    expira = datetime.fromtimestamp(exp, UTC).replace(tzinfo=None)
    db_admins.revocar_token(jti, expira)


def set_auth_cookies(response: Response, token: str, csrf_token: str) -> None:
    """Guarda la sesión del panel admin en dos cookies en vez del JWT plano que el panel
    históricamente devolvía en el JSON de `/auth/login` para que el propio JS lo guardara en
    `sessionStorage` (ver `panel/js/api.js`) — cualquier XSS futuro en el panel podía leerlo
    de ahí y robar la sesión completa. `access_token` es `HttpOnly` (inalcanzable desde JS);
    `csrf_token` no lo es, porque el panel sí necesita leerla para reenviarla como header en
    escrituras (ver `verificar_csrf`) — no es sensible por sí sola, solo sirve junto con la
    cookie HttpOnly. `SameSite=Strict` porque el panel nunca necesita que viaje en un request
    de origen distinto; `Secure` según `HTTPS_ACTIVO`."""
    max_age = TOKEN_EXPIRE_HOURS * 3600
    response.set_cookie("access_token", token, httponly=True, secure=HTTPS_ACTIVO,
                         samesite="strict", max_age=max_age, path="/")
    response.set_cookie("csrf_token", csrf_token, httponly=False, secure=HTTPS_ACTIVO,
                         samesite="strict", max_age=max_age, path="/")


def borrar_auth_cookies(response: Response) -> None:
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("csrf_token", path="/")


def verificar_csrf(request: Request, payload: dict) -> None:
    """Si la autenticación de este request vino de la cookie `access_token` (no de un header
    `Authorization: Bearer`, que un navegador nunca adjunta solo — eso lo hace a mano el JS
    del panel o un script), el navegador manda la cookie automáticamente en cualquier
    request, incluido uno de origen cruzado. `SameSite=Strict` ya bloquea eso en navegadores
    actuales, pero como defensa en profundidad se exige además, en métodos que cambian
    estado, un header `X-CSRF-Token` igual al claim `csrf` firmado dentro del propio JWT
    (patrón doble-submit: no hace falta guardar nada extra en el servidor — alcanza con que
    el mismo valor también viaje en la cookie legible `csrf_token` y el panel la reenvíe)."""
    if request.method not in _METODOS_MUTANTES:
        return
    header_csrf = request.headers.get("X-CSRF-Token", "")
    if not header_csrf or not hmac.compare_digest(header_csrf, payload.get("csrf", "")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Token CSRF inválido o ausente")
