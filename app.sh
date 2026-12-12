#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ENV_FILE="$ROOT_DIR/.env.enterprise"
COMPOSE_FILE="$ROOT_DIR/deployments/enterprise/docker-compose.yml"
PROJECT_NAME=plane-enterprise
ACTION=${1:-start}
source "$ROOT_DIR/deployments/enterprise/source-fingerprint.sh"

initialize_config() {
  if [[ -e "$ENV_FILE" ]]; then
    [[ -f "$ENV_FILE" ]] || { echo "Configuration path is not a regular file." >&2; exit 1; }
    return
  fi
  local public_host=${PLANE_PUBLIC_HOST:-localhost}
  local admin_email=${PLANE_ADMIN_EMAIL:-}
  [[ "$public_host" =~ ^[a-zA-Z0-9.-]+$ ]] || { echo "Invalid PLANE_PUBLIC_HOST." >&2; exit 1; }
  [[ -z "$admin_email" || "$admin_email" =~ ^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+$ ]] || {
    echo "Invalid PLANE_ADMIN_EMAIL." >&2; exit 1;
  }
  local identifier
  identifier=$(openssl rand -hex 6)
  umask 077
  cat > "$ENV_FILE" <<EOF
PLANE_PUBLIC_HOST=$public_host
PLANE_ADMIN_EMAIL=$admin_email
PLANE_DB_NAME=plane_$identifier
PLANE_DB_USER=plane_$identifier
PLANE_DB_PASSWORD=$(openssl rand -hex 24)
PLANE_S3_BUCKET=plane-test-$identifier
PLANE_S3_ACCESS_KEY=plane$identifier
PLANE_S3_SECRET_KEY=$(openssl rand -hex 24)
PLANE_S3_POLICY=plane_test_$identifier
PLANE_MQ_USER=plane_$identifier
PLANE_MQ_PASSWORD=$(openssl rand -hex 24)
PLANE_SECRET_KEY=$(openssl rand -hex 32)
PLANE_LIVE_SECRET_KEY=$(openssl rand -hex 32)
PLANE_HERMES_TOKEN=$(openssl rand -hex 32)
EOF
  echo "Created private instance configuration: $ENV_FILE"
}

prepare_hermes() {
  if [[ -z "${PLANE_HERMES_TOKEN:-}" ]]; then
    PLANE_HERMES_TOKEN=$(openssl rand -hex 32)
    umask 077
    printf 'PLANE_HERMES_TOKEN=%s\n' "$PLANE_HERMES_TOKEN" >> "$ENV_FILE"
    export PLANE_HERMES_TOKEN
  fi
  [[ "$PLANE_HERMES_TOKEN" =~ ^[a-fA-F0-9]{64}$ ]] || { echo "Invalid Hermes service token." >&2; exit 1; }
  local runtime="$ROOT_DIR/.plane-hermes-runtime"
  if [[ ! -d "$runtime/source" || ! -d "$runtime/site-packages" ]]; then
    local existing=${PLANE_HERMES_SOURCE_RUNTIME:-}
    [[ ! -e "$runtime" ]] || { echo "Incomplete Hermes runtime: $runtime" >&2; exit 1; }
    [[ -d "$existing/source" && -d "$existing/venv/lib/python3.14/site-packages" ]] || {
      echo "Set PLANE_HERMES_SOURCE_RUNTIME to an audited Hermes Python 3.14 runtime before the first start." >&2
      exit 1
    }
    local temporary="$ROOT_DIR/.plane-hermes-runtime.$$.tmp"
    [[ ! -e "$temporary" ]] || { echo "Temporary runtime path exists: $temporary" >&2; exit 1; }
    mkdir -m 700 "$temporary"
    cp -a --reflink=auto "$existing/source" "$temporary/source"
    cp -a --reflink=auto "$existing/venv/lib/python3.14/site-packages" "$temporary/site-packages"
    mv -T "$temporary" "$runtime"
  fi
  mkdir -p -m 700 "$ROOT_DIR/.plane-hermes-data"
  export PLANE_HERMES_UID=${PLANE_HERMES_UID:-$(id -u)}
  export PLANE_HERMES_GID=${PLANE_HERMES_GID:-$(id -g)}
  export PLANE_HERMES_CODE_VERSION
  PLANE_HERMES_CODE_VERSION=$(sha256sum "$ROOT_DIR/deployments/enterprise/hermes/service.py" \
    "$ROOT_DIR/deployments/enterprise/hermes/agent_worker.py" \
    "$ROOT_DIR/deployments/enterprise/hermes/model_probe.py" \
    "$ROOT_DIR/deployments/enterprise/hermes/staged_memory.py" \
    "$ROOT_DIR/deployments/enterprise/hermes/source_catalog.py" \
    "$ROOT_DIR/deployments/enterprise/hermes/native_history.py" | sha256sum | cut -d ' ' -f 1)
}

load_config() {
  [[ -f "$ENV_FILE" ]] || { echo "No configuration exists. Run ./app.sh first." >&2; exit 1; }
  set -a
  # This file is generated locally, owner-only, and contains this instance's settings.
  source "$ENV_FILE"
  set +a
}

compose() {
  docker compose --project-name "$PROJECT_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

build_frontend() {
  if docker image inspect plane-enterprise-frontend:local >/dev/null 2>&1 && \
    docker run --rm --network none -v "$ROOT_DIR:/source:ro" --entrypoint node \
      plane-enterprise-frontend:local /source/deployments/enterprise/check-frontend-deps.cjs; then
    local image_id
    image_id=$(docker image inspect --format '{{.Id}}' plane-enterprise-frontend:local)
    export PLANE_FRONTEND_BASE_IMAGE="plane-enterprise-frontend:deps-${image_id:7:12}"
    docker tag plane-enterprise-frontend:local "$PLANE_FRONTEND_BASE_IMAGE"
    docker compose --project-name "$PROJECT_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
      -f "$ROOT_DIR/deployments/enterprise/docker-compose-frontend-reuse.yml" build live gateway
  else
    compose build live gateway
  fi
}

case "$ACTION" in
  start)
    command -v docker >/dev/null || { echo "Docker is required." >&2; exit 1; }
    command -v openssl >/dev/null || { echo "OpenSSL is required." >&2; exit 1; }
    initialize_config
    load_config
    prepare_hermes
    bash "$ROOT_DIR/deployments/enterprise/provision.sh"
    for image in \
      hzbtkbx5vqtzt01mca.xuanyuan.run/redis:7-alpine \
      hzbtkbx5vqtzt01mca.xuanyuan.run/rabbitmq:3.13.6-management-alpine \
      hzbtkbx5vqtzt01mca.xuanyuan.run/python:3.14.7-slim; do
      docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
    done
    # A verified prebuilt release can start without repeating network downloads.
    # Any source, public-host or image change makes this fall back to a build.
    if plane_prebuilt_images_current "$ROOT_DIR" "$PLANE_PUBLIC_HOST"; then
      echo "Using the verified installed images."
    else
      # Build shared images first: services such as worker and space use images
      # produced by other services and must never be pulled from a registry.
      compose build api
      build_frontend
    fi
    compose up -d --no-build --pull never
    compose ps -a
    if [[ -n "$PLANE_ADMIN_EMAIL" ]]; then
      python3 "$ROOT_DIR/deployments/enterprise/bootstrap-admin.py" \
        --host "$PLANE_PUBLIC_HOST" --email "$PLANE_ADMIN_EMAIL" \
        --password-file "$ROOT_DIR/.plane-admin-password"
    fi
    echo "Web: http://$PLANE_PUBLIC_HOST:6676/"
    echo "Admin: http://$PLANE_PUBLIC_HOST:6677/god-mode/"
    echo "Share: http://$PLANE_PUBLIC_HOST:6678/spaces/"
    ;;
  stop)
    load_config
    compose stop
    ;;
  restart)
    load_config
    compose restart
    ;;
  status)
    load_config
    compose ps -a
    ;;
  logs)
    load_config
    shift
    compose logs --tail=100 "$@"
    ;;
  *)
    echo "Usage: ./app.sh [start|stop|restart|status|logs [service...]]" >&2
    exit 2
    ;;
esac
