#!/usr/bin/env bash
set -euo pipefail

# Despliegue automático (modelo "pull") del servidor de producción.
#
# El servidor vive en la red local de la universidad y no es alcanzable desde
# GitHub, así que en vez de que GitHub "empuje" el despliegue, este script
# corre periódicamente en el propio servidor (timer systemd, ver
# instalar_autodeploy.sh) y:
#
#   1. Hace `git fetch` de origin/main.
#   2. Si hay un commit nuevo, espera a que el CI de GitHub Actions de ESE
#      commit haya terminado en verde (si falló o sigue corriendo, no hace
#      nada y lo reintenta en la próxima pasada).
#   3. Hace backup de MySQL (backup_db.sh) antes de tocar nada.
#   4. Avanza el checkout (--ff-only) y reconstruye/levanta el stack de
#      producción (docker-compose.prod.yml).
#   5. Espera a que el contenedor `servidor` quede "healthy". Si no, vuelve
#      al commit anterior, reconstruye, y marca el commit como fallido para
#      no reintentarlo en bucle (se reintenta solo cuando llegue otro commit
#      a main, o borrando el archivo de estado).
#
# Corre desde cualquier directorio: ubica la raíz del repo a partir de su
# propia ruta. Necesita: git, docker (con compose v2), curl, python3, y que
# el usuario que lo corre pertenezca al grupo `docker`.
#
# Variables de entorno opcionales (en el servicio systemd se leen de
# /etc/biblioteca-autodeploy.env):
#   DEPLOY_BRANCH      rama a desplegar (default: main)
#   COMPOSE_FILE       archivo compose (default: docker-compose.prod.yml)
#   REQUIRE_CI         1 = exigir CI en verde (default), 0 = no consultarlo
#   GITHUB_TOKEN       opcional; sin token la API pública de GitHub permite
#                      60 consultas/hora, suficiente para un timer de 5 min
#   HEALTH_TIMEOUT     segundos a esperar el estado healthy (default: 180)
#   BACKUP_DIR         destino de backups previos al despliegue
#                      (default: ./backups)
#   SKIP_BACKUP        1 = no hacer backup previo (no recomendado)
#
# Uso manual:
#   ./servidor/scripts/autodeploy.sh
#
# Todo va envuelto en main() a propósito: el propio `git merge` puede
# reescribir este archivo mientras bash lo está leyendo; como bash ya parseó
# la función completa antes de ejecutarla, el cambio no le afecta.

main() {
    local script_dir repo_dir
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    repo_dir="$(cd "$script_dir/../.." && pwd)"
    cd "$repo_dir"

    local branch="${DEPLOY_BRANCH:-main}"
    local compose_file="${COMPOSE_FILE:-docker-compose.prod.yml}"
    local require_ci="${REQUIRE_CI:-1}"
    local health_timeout="${HEALTH_TIMEOUT:-180}"
    local backup_dir="${BACKUP_DIR:-./backups}"
    local state_dir="$repo_dir/.autodeploy"
    local failed_file="$state_dir/ultimo_fallido"

    mkdir -p "$state_dir"

    # Un solo despliegue a la vez (el timer podría dispararse mientras un
    # build largo sigue corriendo).
    exec 9>"$state_dir/lock"
    if ! flock -n 9; then
        log "Ya hay un despliegue en curso — salgo."
        return 0
    fi

    [[ -f "$compose_file" ]] || fallar "No existe $compose_file en $repo_dir."

    local actual
    actual="$(git rev-parse --abbrev-ref HEAD)"
    [[ "$actual" == "$branch" ]] \
        || fallar "El checkout está en '$actual', no en '$branch'. Cambialo a mano (git switch $branch)."

    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        fallar "Hay cambios locales sin commit en el servidor; no se despliega encima de ellos."
    fi

    timeout 60 git fetch --quiet origin "$branch" || { log "git fetch falló (¿sin red?) — reintento en la próxima pasada."; return 0; }

    local local_rev remote_rev
    local_rev="$(git rev-parse HEAD)"
    remote_rev="$(git rev-parse "origin/$branch")"

    if [[ "$local_rev" == "$remote_rev" ]]; then
        return 0
    fi

    if ! git merge-base --is-ancestor "$local_rev" "$remote_rev"; then
        fallar "origin/$branch no es descendiente de HEAD (¿force-push?). Revisá a mano."
    fi

    if [[ -f "$failed_file" && "$(cat "$failed_file")" == "$remote_rev" ]]; then
        # Ya se intentó y falló el healthcheck; no reintentar en bucle.
        return 0
    fi

    if [[ "$require_ci" == "1" ]]; then
        local estado
        estado="$(estado_ci "$remote_rev")"
        case "$estado" in
            ok) ;;
            pendiente) log "CI de ${remote_rev:0:7} todavía corriendo — espero."; return 0 ;;
            *) log "CI de ${remote_rev:0:7}: $estado — no se despliega."; return 0 ;;
        esac
    fi

    log "Desplegando ${local_rev:0:7} -> ${remote_rev:0:7}"
    git log --oneline "$local_rev..$remote_rev" | sed 's/^/    /'

    if [[ "${SKIP_BACKUP:-0}" != "1" ]] && db_corriendo "$compose_file"; then
        log "Backup previo de MySQL en $backup_dir ..."
        "$repo_dir/servidor/scripts/backup_db.sh" "$backup_dir" "$compose_file" \
            || fallar "El backup falló; se cancela el despliegue para no arriesgar datos."
    fi

    git merge --ff-only --quiet "origin/$branch"

    if levantar "$compose_file" && esperar_healthy "$compose_file" "$health_timeout"; then
        rm -f "$failed_file"
        log "Despliegue OK: $(git log -1 --format='%h %s')"
        docker image prune -f >/dev/null 2>&1 || true
        return 0
    fi

    log "ERROR: ${remote_rev:0:7} no quedó healthy — rollback a ${local_rev:0:7}."
    echo "$remote_rev" >"$failed_file"
    docker compose -f "$compose_file" logs --tail=50 servidor 2>&1 | sed 's/^/    /' || true
    git reset --hard --quiet "$local_rev"
    if levantar "$compose_file" && esperar_healthy "$compose_file" "$health_timeout"; then
        log "Rollback OK: sigue corriendo ${local_rev:0:7}."
    else
        log "ERROR CRÍTICO: el rollback tampoco quedó healthy. Intervención manual necesaria."
    fi
    return 1
}

log() { echo "[autodeploy $(date '+%F %T')] $*"; }
fallar() { log "ERROR: $*"; exit 1; }

levantar() {
    docker compose -f "$1" up -d --build --remove-orphans
}

db_corriendo() {
    [[ -n "$(docker compose -f "$1" ps -q --status running db 2>/dev/null)" ]]
}

esperar_healthy() {
    local compose_file="$1" limite="$2" cid estado transcurrido=0
    while (( transcurrido < limite )); do
        cid="$(docker compose -f "$compose_file" ps -q servidor 2>/dev/null || true)"
        if [[ -n "$cid" ]]; then
            estado="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo desconocido)"
            case "$estado" in
                healthy) return 0 ;;
                unhealthy|exited|dead) return 1 ;;
            esac
        fi
        sleep 5
        transcurrido=$((transcurrido + 5))
    done
    return 1
}

# Imprime: ok | pendiente | fallido | sin-ci | error-api
estado_ci() {
    local sha="$1" url slug
    url="$(git remote get-url origin)"
    slug="$(sed -E 's#^.*github\.com[:/]+##; s#\.git$##' <<<"$url")"

    local -a auth=()
    [[ -n "${GITHUB_TOKEN:-}" ]] && auth=(-H "Authorization: Bearer $GITHUB_TOKEN")

    local json
    json="$(curl -fsSL --max-time 20 "${auth[@]}" \
        -H "Accept: application/vnd.github+json" \
        "https://api.github.com/repos/$slug/commits/$sha/check-runs?per_page=100")" \
        || { echo error-api; return 0; }

    python3 -c '
import json, sys
# Solo el run más reciente de cada job (los re-runs y las corridas
# programadas dejan varios), sin los de Dependabot, que GitHub también
# cuelga del commit pero no son el CI del código.
ultimos = {}
for r in json.load(sys.stdin).get("check_runs", []):
    if "dependabot" in r["name"].lower():
        continue
    if r["name"] not in ultimos or r["id"] > ultimos[r["name"]]["id"]:
        ultimos[r["name"]] = r
runs = list(ultimos.values())
if not runs:
    print("sin-ci")
elif any(r["status"] != "completed" for r in runs):
    print("pendiente")
elif all(r["conclusion"] in ("success", "skipped", "neutral") for r in runs):
    print("ok")
else:
    print("fallido")
' <<<"$json"
}

main "$@"
