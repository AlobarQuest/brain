#!/bin/sh
set -e
: "${BRAIN_TYPE:?BRAIN_TYPE is required}"
BRAIN_DIR="src/brains/${BRAIN_TYPE}"
[ -d "$BRAIN_DIR" ] || { echo "unknown BRAIN_TYPE: $BRAIN_TYPE" >&2; exit 1; }

alembic -c "${BRAIN_DIR}/alembic.ini" upgrade head

if [ -f "${BRAIN_DIR}/seed.py" ]; then
  python -m "src.brains.${BRAIN_TYPE}.seed" --skip-existing
fi

# The public app on $PORT and the admin screen on $ADMIN_PORT, in one process.
exec python -m src.core.serve
