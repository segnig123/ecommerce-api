"""Run e-mail jobs without a Celery worker, logging failures."""

import logging
import threading

from django.db import connections

logger = logging.getLogger(__name__)


def run_safely(job, *args):
    """A mail problem must never break the request that triggered it."""
    try:
        job(*args)
    except Exception:
        # Log the job only: arguments can hold addresses.
        logger.exception("E-mail job %s failed.", getattr(job, "__name__", job))


def run_in_background(job, *args):
    def target():
        try:
            run_safely(job, *args)
        finally:
            connections.close_all()

    threading.Thread(target=target).start()
