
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
        task_ignore_result=True,                  # Results live in the database, not Redis.
        broker_connection_retry_on_startup=True,
        worker_hijack_root_logger=False,
        task_time_limit=3600,
        # Requeue only after a single-file review could reasonably finish.
        broker_transport_options={"visibility_timeout": int(os.environ.get("CODEHUNTER_VISIBILITY_TIMEOUT", "900")),
                                  "unacked_restore_interval": int(os.environ.get("CODEHUNTER_RESTORE_INTERVAL", "30")),
                                  "unacked_restore_throttle": 1},
    )
    return app


app = make_celery()
