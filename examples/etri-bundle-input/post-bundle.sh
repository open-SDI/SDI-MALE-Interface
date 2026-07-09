#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
API_BASE_URL="${API_BASE_URL:-http://localhost:8000}"
BUNDLE_FILE="${BUNDLE_FILE:-$SCRIPT_DIR/object-detection-bundle.json}"
MODE="${1:-render}"

case "$MODE" in
  render)
    ENDPOINT="${ENDPOINT:-/v1/render-bundle}"
    ;;
  apply)
    ENDPOINT="${ENDPOINT:-/v1/apply-bundle}"
    ;;
  *)
    echo "usage: API_BASE_URL=http://host:8000 $0 [render|apply]" >&2
    echo "       BUNDLE_FILE=/path/to/bundle.json $0 render" >&2
    exit 2
    ;;
esac

if [ ! -f "$BUNDLE_FILE" ]; then
  echo "bundle file not found: $BUNDLE_FILE" >&2
  exit 1
fi

curl -sS \
  --fail \
  -X POST "${API_BASE_URL%/}${ENDPOINT}" \
  -H "Content-Type: application/json" \
  --data-binary "@${BUNDLE_FILE}"
printf "\n"
