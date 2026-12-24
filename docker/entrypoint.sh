#!/bin/sh
set -eu

# The API container enables RUN_MIGRATIONS=true. Worker/beat containers skip this because
# they wait for the API healthcheck before starting.
if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
    echo "Applying database migrations..."
    alembic upgrade head
fi

exec "$@"
