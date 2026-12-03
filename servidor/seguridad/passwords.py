"""Hash y verificación de contraseñas de admin (PBKDF2), política de contraseñas nuevas y
API keys de las PCs."""

import hashlib
import hmac
import secrets
from typing import Optional

from contrasenas_publicadas import es_contrasena_publicada

PBKDF2_ITERACIONES = 600_000  # recomendación OWASP (2023+) para PBKDF2-HMAC-SHA256

# Política de contraseñas del panel. Mínimo de 12 caracteres: con un único rol de admin y sin
# segundo factor, la contraseña es la única barrera ante quien llegue al panel. Máximo de 128 para
# acotar el costo de PBKDF2 por request y rechazar cuerpos absurdos antes de hashearlos.
PASSWORD_MIN_LONGITUD = 12
PASSWORD_MAX_LONGITUD = 128


def _parsear_hash(hash_almacenado: str) -> tuple[int, bytes, str]:
    """Descompone un hash `pbkdf2_sha256$<iteraciones>$<salt_hex>$<hash_hex>`. Lanza ValueError si
    el formato no es válido (algoritmo distinto, número de campos incorrecto, hex inválido, etc.)."""
    algoritmo, iteraciones_s, salt_hex, hash_hex = hash_almacenado.split("$")
    if algoritmo != "pbkdf2_sha256":
        raise ValueError(f"algoritmo desconocido: {algoritmo}")
    return int(iteraciones_s), bytes.fromhex(salt_hex), hash_hex


def verificar_password(password: str, hash_almacenado: str) -> bool:
    """Verifica `password` contra un hash generado con `generar_hash()` (o con el script
    standalone `servidor/generar_hash_admin.py`). Nunca compara contraseñas en texto plano:
    así ni el `.env` ni la base de datos guardan la contraseña real, solo su hash."""
    try:
        iteraciones, salt, hash_hex = _parsear_hash(hash_almacenado)
    except (ValueError, AttributeError):
        return False
    derivado = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iteraciones)
    return hmac.compare_digest(derivado.hex(), hash_hex)


def generar_hash(password: str) -> str:
    """Genera un hash `pbkdf2_sha256$<iteraciones>$<salt_hex>$<hash_hex>` para guardar en la
    tabla `admins`. Usado por `PUT /auth/password`; el script `generar_hash_admin.py` tiene su
    propia copia de esta lógica porque corre standalone, fuera del paquete de la app."""
    salt = secrets.token_bytes(16)
    derivado = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERACIONES)
    return f"pbkdf2_sha256${PBKDF2_ITERACIONES}${salt.hex()}${derivado.hex()}"


# Hash "señuelo" contra el que se verifica en login() cuando el username no existe, para que
# ese caso corra igual el PBKDF2 completo (mismas iteraciones) que uno con username real y
# contraseña incorrecta. Sin esto, "usuario no existe" corta antes de calcular el PBKDF2 y
# responde medibles milisegundos antes que "contraseña incorrecta" — un atacante puede usar esa
# diferencia de tiempo para enumerar qué usuarios de admin existen. Se calcula una sola vez al
# importar el módulo (no en cada request) porque el hash en sí es irrelevante, solo importa que
# tenga el formato/costo de uno real.
HASH_SENUELO = generar_hash(secrets.token_hex(16))


def validar_password_nueva(password: str, username: str) -> Optional[str]:
    """Devuelve el motivo por el que `password` no se acepta como contraseña nueva, o None si
    cumple la política."""
    if len(password) < PASSWORD_MIN_LONGITUD:
        return f"La nueva contraseña debe tener al menos {PASSWORD_MIN_LONGITUD} caracteres"
    if len(password) > PASSWORD_MAX_LONGITUD:
        return f"La nueva contraseña no puede superar los {PASSWORD_MAX_LONGITUD} caracteres"
    if password.strip().lower() == username.strip().lower():
        return "La nueva contraseña no puede ser igual al nombre de usuario"
    if es_contrasena_publicada(password):
        return "Esa contraseña está publicada en el repositorio del proyecto; elegí otra"
    return None


def generar_api_key() -> str:
    """Genera una API key nueva para una PC (`POST /pcs/{pc_id}/api-key`).
    Alta entropía por construcción (256 bits de `secrets`), a diferencia de
    una contraseña elegida por una persona."""
    return secrets.token_urlsafe(32)


def hash_api_key(api_key: str) -> str:
    """Hash de una API key de PC para guardar en `pcs.api_key_hash`. A
    diferencia de `generar_hash()` (PBKDF2, 600k iteraciones, pensado para
    contraseñas de baja entropía elegidas por una persona), esta key la
    genera siempre el propio servidor con suficiente entropía como para que
    un hash simple sea seguro contra fuerza bruta — no hace falta pagar el
    costo de cómputo de PBKDF2 en cada request de los kioskos."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()
