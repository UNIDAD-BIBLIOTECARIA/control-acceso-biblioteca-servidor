"""Dependencias de FastAPI que comparten los routers: quién hace el request (`require_auth`,
`require_kiosk_or_admin`), qué PC puede tocar (`verificar_pc_id`, `PcId`) y cuántas veces por
minuto (`limitar_lecturas_estudiante`, `limitar_escrituras_kiosko`)."""

import hmac
import logging
import os
from typing import Annotated, Optional

from db import pcs as db_pcs
from fastapi import Depends, Header, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from models.tipos import PC_ID_PATTERN
from rate_limit import VentanaDeslizante, client_ip
from seguridad.passwords import hash_api_key
from seguridad.tokens import verificar_csrf, verify_token

log = logging.getLogger("uvicorn.error")

KIOSK_API_KEY = os.environ.get("KIOSK_API_KEY", "")

# Tipo para el `pc_id` recibido como segmento de URL (`/pcs/{pc_id}/...`,
# `/pcs/{pc_id}/hardware`) — mismo `PC_ID_PATTERN` que ya validan los payloads
# de estado/sync/hardware (ver models/tipos.py). Antes de esto un pc_id con
# saltos de línea llegaba tal cual hasta los logs de routers/pcs.py; con el
# patrón, FastAPI rechaza esa URL con 422 antes de que el endpoint corra.
PcId = Annotated[str, Path(pattern=PC_ID_PATTERN)]

bearer_scheme = HTTPBearer(auto_error=False)

LECTURAS_ESTUDIANTE_MAX_POR_MINUTO = int(os.environ.get("ESTUDIANTES_MAX_LECTURAS_MIN") or 30)
KIOSKO_MAX_ESCRITURAS_MIN = int(os.environ.get("KIOSKO_MAX_ESCRITURAS_MIN") or 60)

lecturas_estudiante = VentanaDeslizante(LECTURAS_ESTUDIANTE_MAX_POR_MINUTO, ventana_s=60)
escrituras_kiosko = VentanaDeslizante(KIOSKO_MAX_ESCRITURAS_MIN, ventana_s=60)


def _autenticar_admin(request: Request, credentials: Optional[HTTPAuthorizationCredentials]) -> dict:
    """Verifica un JWT de admin llegado por `Authorization: Bearer` (scripts/API — no exige
    CSRF, un navegador nunca lo adjunta por su cuenta) o por la cookie `access_token` del
    panel web (sí exige CSRF vía `verificar_csrf`)."""
    if credentials is not None:
        return verify_token(credentials.credentials)
    token = request.cookies.get("access_token")
    if token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token requerido")
    payload = verify_token(token)
    verificar_csrf(request, payload)
    return payload


def require_auth(request: Request, credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)) -> dict:
    """Exige un JWT de admin válido por `Authorization: Bearer` o por la cookie `access_token`
    (panel web) — 401 si falta o no verifica."""
    return _autenticar_admin(request, credentials)


def require_kiosk_or_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    x_kiosk_key: Optional[str] = Header(None, alias="X-Kiosk-Key"),
    x_pc_id: Optional[str] = Header(None, alias="X-PC-Id", pattern=PC_ID_PATTERN),
) -> dict:
    """Acepta JWT de admin (`Authorization: Bearer` o la cookie `access_token` del panel) o la
    API key de kiosko (`X-Kiosk-Key`). La key de kiosko es por PC: el cliente manda también
    `X-PC-Id` y se valida contra el hash guardado en `pcs.api_key_hash` para esa PC (generado
    desde el panel con `POST /pcs/{pc_id}/api-key`), así una key filtrada de un equipo se puede
    revocar (`DELETE /pcs/{pc_id}/api-key`) sin afectar a los demás y el `sub` del actor
    identifica a la PC real, no una etiqueta genérica.

    Solo si la PC de `X-PC-Id` **no** tiene key propia configurada se compara contra la
    `KIOSK_API_KEY` compartida (`.env`), como vía de compatibilidad para equipos que
    todavía no se migraron a una key propia. Una PC que ya tiene key propia solo acepta
    esa key: si no, la clave compartida seguiría abriendo la PC después de revocar o rotar
    su key. La vía compartida también exige `X-PC-Id` y devuelve un actor con ese `pc_id`,
    así `verificar_pc_id` le impide escribir datos de otras PCs y el rate limit se cuenta
    por PC. Si `KIOSK_API_KEY` no está configurada, esa vía queda siempre cerrada (nunca
    cae a un valor por defecto adivinable)."""
    if x_kiosk_key and x_pc_id:
        api_key_hash = db_pcs.obtener_api_key_hash(x_pc_id)
        if api_key_hash:
            if hmac.compare_digest(hash_api_key(x_kiosk_key), api_key_hash):
                return {"sub": x_pc_id, "role": "kiosk", "pc_id": x_pc_id}
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API key inválida para esta PC")
        if KIOSK_API_KEY and hmac.compare_digest(x_kiosk_key, KIOSK_API_KEY):
            log.warning(
                "Kiosko %s autenticado con la API key compartida (sin key propia configurada). "
                "Generar una key dedicada desde el panel (POST /pcs/{pc_id}/api-key).",
                x_pc_id,
            )
            return {"sub": x_pc_id, "role": "kiosk", "pc_id": x_pc_id}
    if credentials is not None or "access_token" in request.cookies:
        return _autenticar_admin(request, credentials)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Se requiere JWT de admin o API key de kiosko")


def verificar_pc_id(actor: dict, pc_id: str) -> None:
    """Si el actor es un kiosko (con su API key propia o con la KIOSK_API_KEY
    compartida, que también queda atada al `X-PC-Id`), solo puede escribir
    datos para esa misma PC. Sin esto, cualquier PC puede suplantar el
    estado/sesiones/hardware de cualquier otra. Un JWT de admin no se restringe."""
    if actor.get("role") == "kiosk" and actor.get("pc_id") and actor["pc_id"] != pc_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="La API key de esta PC no autoriza a reportar datos de otra PC",
        )


def _clave_actor(request: Request, actor: dict) -> str:
    """Los límites de kiosko se cuentan por la credencial (`actor["sub"]`: el `pc_id`, tanto
    con key propia como con la `KIOSK_API_KEY` compartida) y no por IP — así una key filtrada
    reproducida desde varias IPs (proxies, redes distintas) no evade el límite repartiendo los
    requests entre orígenes. Solo si no hay actor identificable se cae a la IP como respaldo."""
    return actor.get("sub") or client_ip(request)


def _limitar(ventana: VentanaDeslizante, request: Request, actor: dict, detalle: str) -> dict:
    if actor.get("role") == "admin":
        return actor
    restante = ventana.consumir(_clave_actor(request, actor))
    if restante is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detalle,
            headers={"Retry-After": str(restante)},
        )
    return actor


def limitar_lecturas_estudiante(request: Request, actor: dict = Depends(require_kiosk_or_admin)) -> dict:
    """Exige JWT de admin o `X-Kiosk-Key` (igual que `require_kiosk_or_admin`) y además limita
    cuántas veces por minuto se puede consultar `GET /estudiantes/{carnet}` con la key de
    kiosko. Sin este límite, cualquiera con la key podría barrer el espacio de carnets y extraer
    los datos de toda la población estudiantil sin fricción. El panel admin (JWT, login
    individual) queda exento."""
    return _limitar(lecturas_estudiante, request, actor, "Demasiadas consultas de estudiantes, espera un momento.")


def limitar_escrituras_kiosko(request: Request, actor: dict = Depends(require_kiosk_or_admin)) -> dict:
    """Igual que `limitar_lecturas_estudiante` pero para los endpoints de escritura autenticados
    con `X-Kiosk-Key` (alta/edición de estudiantes, `/sync`, `/estado`, `/pcs/{id}/hardware`).
    Sin este límite cualquiera con la key podría sobrescribir en masa los datos de todos los
    estudiantes sin fricción. El panel admin (JWT, login individual) queda exento."""
    return _limitar(escrituras_kiosko, request, actor, "Demasiadas escrituras, espera un momento.")


def cobrar_escrituras_kiosko(request: Request, actor: dict, cantidad: int) -> None:
    """Suma `cantidad` escrituras extra a la ventana de `limitar_escrituras_kiosko` para esta
    credencial. `limitar_escrituras_kiosko` cuenta requests, pero un solo `POST /sync` puede dar
    de alta muchos estudiantes; sin este cobro, el límite por minuto no acotaría cuántas fichas
    puede crear una key filtrada. Se cobra después de procesar el request (no se rechaza el lote
    en curso, para que un kiosko con muchas sesiones acumuladas sin red no quede bloqueado para
    siempre) y el exceso frena los requests siguientes hasta que expire la ventana."""
    if actor.get("role") == "admin" or cantidad <= 0:
        return
    escrituras_kiosko.registrar(_clave_actor(request, actor), cantidad)
