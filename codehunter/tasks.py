"""Celery tasks. The real work lives in ``pipeline.review_task`` so it is the same code with or without Celery."""

from __future__ import annotations

from . import pipeline
from .celery_app import app


@app.task(name="codehunter.review_file", acks_late=True)
def review_file_task(**payload):
    return pipeline.review_task(**payload)
