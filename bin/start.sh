#!/bin/sh
# One image, three roles. Set ROLE=web | worker | beat on each Railway service.
set -e
case "${ROLE:-web}" in
  web)
    python manage.py migrate --noinput
    python manage.py seed_channel
    exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers 2 --timeout 60
    ;;
  worker)
    exec celery -A config worker --loglevel=INFO --concurrency="${WORKER_CONCURRENCY:-2}" --max-tasks-per-child=50
    ;;
  beat)
    exec celery -A config beat --loglevel=INFO --schedule=/tmp/celerybeat-schedule
    ;;
  *)
    echo "Unknown ROLE '$ROLE'" >&2; exit 1
    ;;
esac
