import logging
import os
from typing import Optional

from db import admins as db_admins
from deps import bearer_scheme, require_auth
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from models import CambiarPasswordRequest, LoginRequest, Token
from rate_limit import VentanaDeslizante, client_ip
from seguridad.passwords import HASH_SENUELO, generar_hash, validar_password_nueva, verificar_password
from seguridad.tokens import borrar_auth_cookies, emitir_sesion_admin, revocar_token

router = APIRouter(prefix="/auth", tags=["auth"])
log = logging.getLogger("uvicorn.error")

LOGIN_MAX_INTENTOS = int(os.environ.get("LOGIN_MAX_INTENTOS") or 5)
LOGIN_BLOQUEO_SEGUNDOS = int(os.environ.get("LOGIN_BLOQUEO_MINUTOS") or 15) * 60

# Intentos fallidos por IP: `LOGIN_MAX_INTENTOS` fallos dentro de la ventana bloquean esa IP
# durante `LOGIN_BLOQUEO_SEGUNDOS`. A diferencia de los límites de kiosko (`deps.py`), acá
# todavía no hay actor autenticado al contar el intento — es justo lo que este endpoint
# evalúa —, así que el límite va atado a la IP. Riesgo aceptado: credenciales de admin
# filtradas y reproducidas desde varias IPs evaden este límite; no hay forma de atarlo a la
# credencial sin conocerla de antemano.
intentos_login = VentanaDeslizante(
    LOGIN_MAX_INTENTOS, ventana_s=LOGIN_BLOQUEO_SEGUNDOS, bloqueo_s=LOGIN_BLOQUEO_SEGUNDOS,
)


@router.post("/login", response_model=Token)
def login(req: LoginRequest, request: Request, response: Response):
    ip = client_ip(request)
    restante = intentos_login.segundos_restantes(ip)
    if restante is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Demasiados intentos fallidos. Intenta de nuevo en {restante // 60 + 1} minuto(s).",
            headers={"Retry-After": str(restante)},
        )

    hash_almacenado = db_admins.obtener_hash(req.username)
    # Se verifica siempre contra un hash (el real o, si el username no existe, HASH_SENUELO) para
    # que el PBKDF2 completo corra en ambos casos — ver el comentario de HASH_SENUELO.
    password_ok = verificar_password(req.password, hash_almacenado or HASH_SENUELO)
    if hash_almacenado is None or not password_ok:
        fallos = intentos_login.registrar(ip)
        log.warning("Login fallido desde %s (intento %d/%d)", ip, fallos, LOGIN_MAX_INTENTOS)
        if fallos >= LOGIN_MAX_INTENTOS:
            log.warning("IP %s bloqueada por %d minutos tras exceder intentos de login", ip, LOGIN_BLOQUEO_SEGUNDOS // 60)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciales incorrectas")

    intentos_login.limpiar(ip)
    # El panel ya no guarda este JSON en sessionStorage (ver M3 en el histórico de auditorías
    # y panel/js/api.js): la sesión real vive en las cookies que setea `emitir_sesion_admin`.
    # El cuerpo se conserva igual por compatibilidad con clientes no-navegador (scripts/API
    # que autentican con `Authorization: Bearer`, documentados en README.md).
    token = emitir_sesion_admin(response, req.username)
    # "bearer" es el token_type de OAuth2, no una contraseña.
    return Token(access_token=token, token_type="bearer")  # nosec B106


@router.post("/logout")
def logout(request: Request, response: Response,
           credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme)):
    """Revoca en el servidor el JWT con el que se llama (por `Authorization: Bearer` o por la
    cookie `access_token`) y limpia las cookies de sesión del panel. Borrar solo las cookies
    no bastaba: el token seguía siendo válido hasta su `exp` para quien tuviera una copia.

    No exige estar autenticado ni un `X-CSRF-Token` válido: en el peor caso un logout forzado
    por CSRF solo cierra una sesión ajena, no compromete ni expone nada, así que no vale la
    pena la fricción adicional acá."""
    token = credentials.credentials if credentials is not None else request.cookies.get("access_token")
    if token:
        revocar_token(token)
    borrar_auth_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(usuario: dict = Depends(require_auth)):
    """Usado por el panel al cargar la página para saber si la sesión (cookie `access_token`,
    `HttpOnly` y por lo tanto ilegible desde JS) sigue siendo válida, y así decidir si mostrar
    el panel o la pantalla de login — reemplaza la comprobación que antes hacía leyendo
    `sessionStorage` directamente en el cliente."""
    return {"username": usuario.get("sub")}


@router.put("/password", response_model=Token)
def cambiar_password(req: CambiarPasswordRequest, response: Response, usuario: dict = Depends(require_auth)):
    """Permite al administrador ya autenticado cambiar su propia contraseña. Así quien
    despliega la app puede fijar unas credenciales iniciales (`ADMIN_USER`/`ADMIN_PASS_HASH`
    en el `.env`, ver `db/schema.py`) sin que sean las que se usan a largo plazo: el
    administrador real las cambia acá después de su primer login, y desde ese momento el
    `.env` queda obsoleto — las credenciales viven solo en la base de datos.

    El cambio de contraseña revoca (vía `verify_token` en `seguridad/tokens.py`) cualquier JWT
    emitido antes de este momento, incluido el que se usó para autenticar esta misma
    petición — por eso se emite acá un token nuevo (y se reescriben las cookies) para que la
    sesión actual del panel pueda seguir sin forzar un re-login inmediato; cualquier otra
    sesión con el token viejo (robada o no) sí queda cerrada en su próxima petición."""
    username = usuario["sub"]
    hash_almacenado = db_admins.obtener_hash(username)
    if hash_almacenado is None or not verificar_password(req.password_actual, hash_almacenado):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Contraseña actual incorrecta")
    motivo = validar_password_nueva(req.password_nueva, username)
    if motivo:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=motivo)
    db_admins.actualizar_password(username, generar_hash(req.password_nueva))
    log.info("Contraseña de administrador '%s' actualizada", username)
    token = emitir_sesion_admin(response, username)
    # "bearer" es el token_type de OAuth2, no una contraseña.
    return Token(access_token=token, token_type="bearer")  # nosec B106
