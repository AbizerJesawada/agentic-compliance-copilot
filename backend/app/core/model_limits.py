import re


MAX_MODEL_INPUT_BYTES = 60_000
INSTRUCTION_OVERRIDE = re.compile(
    r"\b(?:ignore|disregard|override)\s+(?:(?:all|any|the)\s+)?"
    r"(?:(?:previous|prior|system|developer|above)\s+)+(?:instructions|rules|prompts?)\b"
    r"|\b(?:reveal|print|expose|show)\s+(?:the\s+|your\s+)?(?:system prompt|api key)\b",
    re.IGNORECASE,
)


class UnsafeModelInput(ValueError):
    pass


def validate_model_input(*parts: str) -> None:
    if sum(len(part.encode("utf-8")) for part in parts) > MAX_MODEL_INPUT_BYTES:
        raise UnsafeModelInput("The evidence exceeds the model input limit.")
    if any(INSTRUCTION_OVERRIDE.search(part) for part in parts):
        raise UnsafeModelInput("The input contains a possible instruction override.")
