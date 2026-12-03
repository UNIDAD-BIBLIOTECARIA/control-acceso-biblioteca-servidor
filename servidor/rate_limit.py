"""Rate limiting: una sola clase de ventana deslizante (`VentanaDeslizante`), instanciada para
los intentos de login fallidos (`routers/auth.py`) y para las lecturas y escrituras de los
kioskos (`deps.py`).

El estado vive en memoria de este proceso, no en un almacén compartido. Repartidos entre varios
workers/réplicas de uvicorn, cada uno llevaría su propio contador y un atacante podría repartir
sus intentos entre ellos para esquivar el límite; por eso el despliegue corre un solo proceso
(`docker-entrypoint.sh` aborta si `UVICORN_WORKERS` no es 1, ver docs/desarrollo/despliegue.md)
y los contadores se reinician con cada reinicio del servidor. Para escalar, alcanza con
reimplementar `VentanaDeslizante` sobre una tabla de MySQL o Redis con la misma interfaz.
"""

import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Optional

from fastapi import Request

# IPs de proxies/túneles de confianza (p. ej. Cloudflare Tunnel) que pueden añadir al final
# de X-Forwarded-For la IP real del cliente. Sin esto, cualquier cliente podría falsificar
# el header para esquivar el rate limit, así que por defecto (lista vacía) nunca se confía
# en él y se usa siempre la IP de la conexión TCP directa.
TRUSTED_PROXIES = {ip.strip() for ip in os.environ.get("TRUSTED_PROXIES", "").split(",") if ip.strip()}


def client_ip(request: Request) -> str:
    """IP real del cliente para el rate limiting. Si la conexión TCP directa viene
    de una IP listada en TRUSTED_PROXIES, se recorre X-Forwarded-For de derecha a izquierda
    saltando los proxies de confianza y se usa la primera IP que no lo sea; si no, se usa
    la IP directa. Evita que, detrás de un reverse proxy o túnel no configurado como
    confiable, todas las conexiones legítimas compartan una sola IP y un atacante bloquee a
    todos los administradores con un único origen.

    No se usa el primer valor del header: los proxies (Cloudflare incluido) *añaden* la IP
    que ven al final de un X-Forwarded-For que ya puede traer el cliente, así que todo lo
    que queda a la izquierda de la última IP añadida por un proxy de confianza lo controla
    el atacante, y bastaría con cambiarlo en cada intento para esquivar el bloqueo."""
    directa = request.client.host if request.client else "desconocida"
    if directa not in TRUSTED_PROXIES:
        return directa
    xff = request.headers.get("X-Forwarded-For", "")
    ips = [ip.strip() for ip in xff.split(",") if ip.strip()]
    for ip in reversed(ips):
        if ip not in TRUSTED_PROXIES:
            return ip
    return directa


class VentanaDeslizante:
    """Cuenta eventos por clave (una IP, un `pc_id`) en los últimos `ventana_s` segundos.

    Sin `bloqueo_s`, una clave está limitada mientras tenga `max_eventos` o más en la ventana,
    y se libera sola a medida que los eventos más viejos salen de ella. Con `bloqueo_s`, al
    llegar a `max_eventos` la clave queda bloqueada `bloqueo_s` segundos contados desde ese
    momento y su cuenta vuelve a cero (lo que usa el login).

    FastAPI corre los endpoints síncronos en un threadpool, así que varios requests pueden usar
    la misma instancia a la vez: cada operación toma el lock de la instancia, para que dos
    requests simultáneos no lean la misma ventana y dejen pasar más que el límite. Las claves
    sin eventos recientes ni bloqueo vigente se purgan en cada operación, para que el estado
    no crezca sin límite en un servidor que corre meses."""

    def __init__(
        self,
        max_eventos: int,
        ventana_s: float = 60,
        bloqueo_s: Optional[float] = None,
        reloj: Callable[[], float] = time.time,
    ):
        self.max_eventos = max_eventos
        self.ventana_s = ventana_s
        self.bloqueo_s = bloqueo_s
        self._eventos: dict[str, deque[float]] = {}
        self._bloqueado_hasta: dict[str, float] = {}
        self._reloj = reloj
        self._lock = threading.Lock()

    def segundos_restantes(self, clave: str) -> Optional[int]:
        """Segundos hasta que `clave` vuelva a estar bajo el límite, o None si ya lo está.
        No registra nada."""
        with self._lock:
            return self._restante(clave, self._reloj())

    def consumir(self, clave: str) -> Optional[int]:
        """Si `clave` está bajo el límite, registra un evento y devuelve None. Si no, no
        registra nada y devuelve los segundos de espera. Comprobar y registrar es atómico."""
        with self._lock:
            ahora = self._reloj()
            self._purgar(ahora)
            restante = self._restante(clave, ahora)
            if restante is None:
                self._agregar(clave, ahora, 1)
            return restante

    def registrar(self, clave: str, cantidad: int = 1) -> int:
        """Suma `cantidad` eventos a `clave` sin comprobar antes el límite (para cobrar algo
        que ya ocurrió: un login fallido, las altas de un `/sync`). Devuelve cuántos eventos
        tenía `clave` en la ventana después de sumarlos."""
        with self._lock:
            ahora = self._reloj()
            self._purgar(ahora)
            return self._agregar(clave, ahora, cantidad)

    def limpiar(self, clave: str) -> None:
        """Olvida los eventos y el bloqueo de `clave`."""
        with self._lock:
            self._eventos.pop(clave, None)
            self._bloqueado_hasta.pop(clave, None)

    def reiniciar(self) -> None:
        """Olvida todas las claves."""
        with self._lock:
            self._eventos.clear()
            self._bloqueado_hasta.clear()

    def purgar(self) -> None:
        with self._lock:
            self._purgar(self._reloj())

    def __contains__(self, clave: str) -> bool:
        with self._lock:
            return clave in self._eventos or clave in self._bloqueado_hasta

    def _agregar(self, clave: str, ahora: float, cantidad: int) -> int:
        eventos = self._eventos.setdefault(clave, deque())
        self._recortar(eventos, ahora)
        eventos.extend([ahora] * cantidad)
        total = len(eventos)
        if self.bloqueo_s is not None and total >= self.max_eventos:
            self._bloqueado_hasta[clave] = ahora + self.bloqueo_s
            del self._eventos[clave]
        return total

    def _restante(self, clave: str, ahora: float) -> Optional[int]:
        hasta = self._bloqueado_hasta.get(clave)
        if hasta is not None:
            if hasta > ahora:
                return math.ceil(hasta - ahora)
            del self._bloqueado_hasta[clave]
        eventos = self._eventos.get(clave)
        if not eventos:
            return None
        self._recortar(eventos, ahora)
        if len(eventos) < self.max_eventos:
            return None
        # Vuelve a quedar bajo el límite cuando sale de la ventana el evento que deja
        # `max_eventos - 1` por delante (puede haber más de `max_eventos` si se cobraron con
        # `registrar`).
        sale = eventos[len(eventos) - self.max_eventos] + self.ventana_s
        return max(1, math.ceil(sale - ahora))

    def _recortar(self, eventos: deque[float], ahora: float) -> None:
        limite = ahora - self.ventana_s
        while eventos and eventos[0] <= limite:
            eventos.popleft()

    def _purgar(self, ahora: float) -> None:
        for clave in [c for c, ev in self._eventos.items() if not ev or ev[-1] <= ahora - self.ventana_s]:
            del self._eventos[clave]
        for clave in [c for c, hasta in self._bloqueado_hasta.items() if hasta <= ahora]:
            del self._bloqueado_hasta[clave]
