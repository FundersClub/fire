web: cd src && gunicorn firebot.wsgi --log-file -
worker: cd src && celery -A firebot worker --concurrency=${CELERY_CONCURRENCY:-2} --max-tasks-per-child=${CELERY_MAX_TASKS_PER_CHILD:-500}
beat: cd src && celery -A firebot beat
