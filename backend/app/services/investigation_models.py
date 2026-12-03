"""Route investigation requests through explicitly selected model providers."""

import os
from functools import lru_cache
from typing import Literal

import httpx

from app.core.llm import ProviderUnavailable, provider_gate
from app.core.local_model import run_local_model


Provider = Literal["gemini", "ollama", "gemini_then_ollama"]
LocalModel = Literal["qwen3.5:4b", "granite4.2:8b"]


class ModelNotConfigured(ProviderUnavailable):
    pass


@lru_cache(maxsize=2)
def external_model(schema):
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model="gemini-3.1-flash-lite", temperature=0, timeout=15, max_retries=0,
    ).with_structured_output(schema)


def retryable(error):
    for _ in range(3):
        if isinstance(error, (ProviderUnavailable, TimeoutError, ConnectionError, httpx.TransportError)):
            return True
        code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else getattr(error, "code", None)
        if isinstance(code, int) and (code == 429 or 500 <= code < 600):
            return True
        error = error.__cause__
        if error is None:
            break
    return False


class InvestigationModels:
    def __init__(self, provider: Provider, local_model: LocalModel):
        self.route = ("gemini", "ollama") if provider == "gemini_then_ollama" else (provider,)
        self.local_model = local_model
        self.attempts = []

    def invoke(self, schema, messages, stage):
        for index, provider in enumerate(self.route):
            attempt = {"provider": provider, "stage": stage, "status": "failed", "invoked": False}
            self.attempts.append(attempt)
            try:
                if provider == "gemini":
                    if not (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")):
                        raise ModelNotConfigured("Gemini credentials are unavailable.")
                    with provider_gate.admit():
                        attempt["invoked"] = True
                        result = external_model(schema).invoke(messages)
                else:
                    result = run_local_model(self.local_model, schema, messages, attempt)
                result = schema.model_validate(result)
                attempt["status"] = "completed"
                return result
            except Exception as error:
                attempt["status"] = type(error).__name__
                if index == len(self.route) - 1 or not retryable(error):
                    raise
