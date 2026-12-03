"""Schema-constrained Ollama calls against the local loopback service."""

import httpx

from app.core.llm import ProviderGate


local_provider_gate = ProviderGate(capacity=1)


def structured_chat(client, model, schema, messages, *, output_tokens=650, think=False):
    try:
        response = client.post("/api/chat", json={
            "model": model, "stream": False, "think": think, "keep_alive": "2m",
            "format": schema.model_json_schema(),
            "options": {"temperature": 0, "num_predict": output_tokens},
            "messages": [{"role": {"human": "user", "ai": "assistant"}.get(role, role), "content": content}
                         for role, content in messages],
        })
        response.raise_for_status()
    except httpx.TimeoutException as error:
        raise TimeoutError("The local model timed out.") from error
    except httpx.ConnectError as error:
        raise ConnectionError("The local model is unavailable.") from error
    result = response.json()
    data = schema.model_validate_json(result["message"]["content"])
    return data, {key: result.get(key) for key in ("prompt_eval_count", "eval_count", "total_duration")}


def run_local_model(model, schema, messages, attempt):
    with local_provider_gate.admit(), httpx.Client(
        base_url="http://127.0.0.1:11434", timeout=45, trust_env=False,
    ) as client:
        attempt["invoked"] = True
        return structured_chat(client, model, schema, messages)[0]
