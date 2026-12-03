#!/usr/bin/env bash
set -euo pipefail

# Instala el despliegue automático del servidor como timer systemd: cada
# INTERVALO (5 min por defecto) corre servidor/scripts/autodeploy.sh, que
# despliega origin/main si hay un commit nuevo con el CI en verde.
#
# Correr desde el checkout de producción, con el usuario dueño del repo (no
# con sudo directamente — el script pide sudo solo para escribir en
# /etc/systemd/system):
#
#   ./servidor/scripts/instalar_autodeploy.sh [intervalo]     # ej. 5min
#
# Ver logs:            journalctl -u biblioteca-autodeploy -f
# Forzar una pasada:   sudo systemctl start biblioteca-autodeploy
# Pausar:              sudo systemctl stop biblioteca-autodeploy.timer
# Desinstalar:         ./servidor/scripts/instalar_autodeploy.sh --desinstalar

NOMBRE="biblioteca-autodeploy"
SERVICE_FILE="/etc/systemd/system/$NOMBRE.service"
TIMER_FILE="/etc/systemd/system/$NOMBRE.timer"
ENV_FILE="/etc/$NOMBRE.env"

if [[ "${1:-}" == "--desinstalar" ]]; then
    sudo systemctl disable --now "$NOMBRE.timer" 2>/dev/null || true
    sudo rm -f "$SERVICE_FILE" "$TIMER_FILE"
    sudo systemctl daemon-reload
    echo "Autodeploy desinstalado (se conservó $ENV_FILE si existía)."
    exit 0
fi

INTERVALO="${1:-5min}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
USUARIO="$(id -un)"

if [[ "$USUARIO" == "root" ]]; then
    echo "ERROR: correlo con el usuario dueño del repo, no como root." >&2
    exit 1
fi

for cmd in git docker curl python3 flock; do
    command -v "$cmd" >/dev/null || { echo "ERROR: falta '$cmd'." >&2; exit 1; }
done
docker compose version >/dev/null 2>&1 || { echo "ERROR: falta docker compose v2." >&2; exit 1; }

if ! id -nG "$USUARIO" | tr ' ' '\n' | grep -qx docker; then
    echo "ERROR: '$USUARIO' no está en el grupo docker (sudo usermod -aG docker $USUARIO y volvé a iniciar sesión)." >&2
    exit 1
fi

RAMA="$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD)"
if [[ "$RAMA" != "main" ]]; then
    echo "AVISO: el checkout está en '$RAMA'. El autodeploy solo despliega 'main'."
    echo "       Cambialo con: git -C $REPO_DIR switch main"
fi

[[ -f "$REPO_DIR/.env" ]] || echo "AVISO: no hay $REPO_DIR/.env — el stack no va a levantar sin él."

if [[ ! -f "$ENV_FILE" ]]; then
    sudo tee "$ENV_FILE" >/dev/null <<EOF
# Configuración de $NOMBRE (ver servidor/scripts/autodeploy.sh)
#DEPLOY_BRANCH=main
#COMPOSE_FILE=docker-compose.prod.yml
#REQUIRE_CI=1
#GITHUB_TOKEN=
#HEALTH_TIMEOUT=180
#BACKUP_DIR=./backups
EOF
    sudo chmod 600 "$ENV_FILE"
fi

sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Biblioteca — despliegue automático desde origin/main
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
User=$USUARIO
WorkingDirectory=$REPO_DIR
EnvironmentFile=-$ENV_FILE
ExecStart=$REPO_DIR/servidor/scripts/autodeploy.sh
TimeoutStartSec=30min
EOF

sudo tee "$TIMER_FILE" >/dev/null <<EOF
[Unit]
Description=Revisa origin/main cada $INTERVALO y despliega si hay cambios

[Timer]
OnBootSec=2min
OnUnitInactiveSec=$INTERVALO
Persistent=false

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now "$NOMBRE.timer"

echo ""
echo "Autodeploy instalado: revisa origin/main cada $INTERVALO."
echo "  Logs:          journalctl -u $NOMBRE -f"
echo "  Forzar ahora:  sudo systemctl start $NOMBRE"
echo "  Pausar:        sudo systemctl stop $NOMBRE.timer"
