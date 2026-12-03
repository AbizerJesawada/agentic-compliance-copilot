from contextlib import contextmanager
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from time import monotonic

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI

load_dotenv()


class ProviderUnavailable(RuntimeError):
    """The shared provider has no capacity or is cooling down."""


class ProviderGate:
    def __init__(self, capacity=4, cooldown_seconds=30, clock=monotonic):
        self.slots = BoundedSemaphore(capacity)
        self.lock = Lock()
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self.cooldown_until = 0.0

    @contextmanager
    def admit(self):
        with self.lock:
            if self.clock() < self.cooldown_until or not self.slots.acquire(blocking=False):
                raise ProviderUnavailable("Gemini capacity is temporarily unavailable.")
        try:
            yield
        except Exception as error:
            code = getattr(error, "code", None)
            if isinstance(error, (TimeoutError, ConnectionError)) or (
                isinstance(code, int) and (code == 429 or 500 <= code < 600)
            ):
                with self.lock:
                    self.cooldown_until = self.clock() + self.cooldown_seconds
            raise
        finally:
            self.slots.release()


provider_gate = ProviderGate()


@lru_cache(maxsize=1)
def get_llm() -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        model="gemini-3.1-flash-lite",
        temperature=0,
        timeout=20,
        max_retries=0,
    )
