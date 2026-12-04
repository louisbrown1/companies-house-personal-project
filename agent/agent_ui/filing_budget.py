"""Per-filing deadlines shared with cooperative PDF/OCR workers."""

import asyncio
import logging
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .research_requests import progress_sink


class FilingStopped(BaseException):
    """Escape optional-extraction handlers; the filing boundary records the gap."""


@dataclass
class FilingWork:
    label: str
    deadline: float
    loop: object
    sink: object
    stopped: threading.Event = field(default_factory=threading.Event)

    def check(self):
        if self.stopped.is_set() or time.monotonic() >= self.deadline:
            raise FilingStopped()

    def progress(self, message):
        self.check()
        text = f"{self.label}: {message}"
        logging.getLogger(__name__).info(text)

        if not self.sink:
            return
        future = asyncio.run_coroutine_threadsafe(self.sink(text), self.loop)
        try:
            while True:
                try:
                    future.result(timeout=0.1)
                    return
                except FutureTimeout:
                    self.check()
        finally:
            if not future.done():
                future.cancel()


active_filing = ContextVar("active_filing_work", default=None)


def check_filing():
    work = active_filing.get()
    if work:
        work.check()


def page_progress(page, total, stage):
    work = active_filing.get()
    if work:
        work.progress(f"{stage}, page {page}/{total}")


@contextmanager
def cancellable_ocr_lock(lock):
    while True:
        check_filing()
        if lock.acquire(timeout=0.2):
            break
    try:
        check_filing()
        yield
    finally:
        lock.release()


@asynccontextmanager
async def filing_budget(label, seconds):
    work = FilingWork(
        label, time.monotonic() + seconds, asyncio.get_running_loop(), progress_sink.get()
    )
    token = active_filing.set(work)
    try:
        async with asyncio.timeout(seconds):
            try:
                yield work
            except FilingStopped as exc:
                raise TimeoutError("Filing budget expired") from exc
    finally:
        work.stopped.set()
        active_filing.reset(token)
