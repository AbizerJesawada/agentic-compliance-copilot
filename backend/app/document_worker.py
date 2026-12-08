"""Run with ``python -m app.document_worker`` alongside the native API.

Only queued and expired-lease operations run automatically, with a bounded
attempt count. Failed operations require explicit owner/admin retry so malformed
files cannot spin forever. All processing uses the same durable API runner.
"""
import logging
import signal
from threading import Event

from app.api.documents import execute_document_job
from app.core.logging import configure_logging
from app.core.workspace_store import initialize_database
from app.services.document_jobs import pending_jobs

stopped = Event()


def run_once() -> int:
    count = 0
    for identifier in pending_jobs():
        if stopped.is_set():
            break
        try:
            execute_document_job(identifier)
        except Exception:
            logging.getLogger(__name__).exception("Document operation failed: %s", identifier)
        count += 1
    return count


def main():
    configure_logging()
    initialize_database()
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    while not stopped.is_set():
        run_once()
        stopped.wait(2)


if __name__ == "__main__":
    main()
