"""The Celery application: Redis is the queue, workers run one file review per task.

    celery -A codehunter.celery_app worker -Q codehunter -c 4          (or:  hunt worker -c 4)

Settings come from environment variables (CODEHUNTER_REDIS_URL, CODEHUNTER_DATABASE_URL, ...), so a worker needs
the same variables as the process that submits work. Tasks are acknowledged *after* they finish
(``acks_late``) and a worker takes one task at a time (``prefetch_multiplier=1``): if a worker dies mid-review the
task goes back on the queue, and a slow review never holds up a free worker. Reviews are idempotent, so running
one twice is harmless.
"""

from __future__ import annotations

import os

from .settings import Settings

QUEUE = "codehunter"


def make_celery(settings: Settings | None = None):
    from celery import Celery
    s = settings or Settings.from_env()
    app = Celery("codehunter", broker=s.redis_url, include=["codehunter.tasks"])
    app.conf.update(
        task_default_queue=QUEUE,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,                  # results live in the database, not in Redis
        broker_connection_retry_on_startup=True,
        worker_hijack_root_logger=False,
        task_time_limit=3600,
        # if a worker is killed, its unfinished task is handed to another worker after this many seconds; it must be
        # longer than the slowest single-file review, or a slow review would be started a second time
        broker_transport_options={"visibility_timeout": int(os.environ.get("CODEHUNTER_VISIBILITY_TIMEOUT", "900")),
                                  "unacked_restore_interval": int(os.environ.get("CODEHUNTER_RESTORE_INTERVAL", "30")),   # how often workers look for
                                  "unacked_restore_throttle": 1},                                                       # tasks of dead workers
    )
    return app


app = make_celery()
