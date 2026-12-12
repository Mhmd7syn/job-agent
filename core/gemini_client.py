import os
import re
import json
import time
import random
import logging
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = os.getenv("FREELLMAPI_BASE_URL", "http://127.0.0.1:31415/v1")
DEFAULT_MODEL = os.getenv("FREELLMAPI_MODEL", os.getenv("GEMINI_MODEL", "auto"))
FALLBACK_MODEL = os.getenv("FREELLMAPI_FALLBACK_MODEL", os.getenv("GEMINI_FALLBACK_MODEL", "auto"))

_RETRYABLE_PATTERNS = [
    "429",
    "500",
    "502",
    "503",
    "504",
    "quota",
    "resource_exhausted",
    "resourceexhausted",
    "unavailable",
    "high demand",
    "spikes in demand",
    "overloaded",
    "10051",
    "10053",
    "10054",
    "10060",
    "getaddrinfo",
    "timeout",
    "timed out",
    "connection",
    "connection reset",
    "deadline exceeded",
]


def is_retryable_gemini_error(error: Exception) -> bool:
    """Checks whether an exception represents a retryable rate limit or transient glitch."""
    err_str = str(error).lower()
    return any(pattern in err_str for pattern in _RETRYABLE_PATTERNS)


@dataclass
class FreeLLMAPIResponse:
    """Normalized response from the FreeLLMAPI gateway."""
    text: str
    model: str


def _cfg_get(config: Any, key: str, default: Any = None) -> Any:
    """Reads a config field from either a dict or an attribute-style object."""
    if config is None:
        return default
    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)


def _parts_to_text(parts: Any) -> str:
    """Flattens genai-style parts (objects or dicts) into plain text."""
    if not parts:
        return ""
    texts = []
    for p in parts:
        if isinstance(p, str):
            texts.append(p)
        elif isinstance(p, dict):
            t = p.get("text")
            if isinstance(t, str):
                texts.append(t)
        else:
            t = getattr(p, "text", None)
            if isinstance(t, str):
                texts.append(t)
    return "\n".join(t for t in texts if t)


def _system_instruction_to_text(system_instruction: Any) -> str:
    if system_instruction is None:
        return ""
    if isinstance(system_instruction, str):
        return system_instruction
    if isinstance(system_instruction, dict):
        return _parts_to_text(system_instruction.get("parts"))
    return _parts_to_text(getattr(system_instruction, "parts", None))


def _contents_to_messages(contents: Any) -> List[dict]:
    """Converts genai-style contents (str, Content objects, or dicts) to OpenAI messages."""
    if contents is None:
        return []
    if isinstance(contents, str):
        return [{"role": "user", "content": contents}]
    if isinstance(contents, dict):
        contents = [contents]

    messages = []
    for item in contents:
        if isinstance(item, str):
            messages.append({"role": "user", "content": item})
            continue
        if isinstance(item, dict):
            role = item.get("role")
            parts = item.get("parts")
        else:
            role = getattr(item, "role", None)
            parts = getattr(item, "parts", None)
        text = _parts_to_text(parts)
        if text:
            if role == "model":
                role = "assistant"
            messages.append({"role": role or "user", "content": text})
    return messages


def _extract_json_schema(response_schema: Any) -> Optional[dict]:
    """Best-effort extraction of a JSON schema from a genai response_schema."""
    getter = getattr(response_schema, "model_json_schema", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            pass
    if isinstance(response_schema, dict):
        return response_schema
    try:
        return json.loads(json.dumps(response_schema))
    except Exception:
        return None


def _build_json_instruction(schema: Optional[dict]) -> str:
    """Builds the JSON-only system instruction, optionally constrained by a schema."""
    base = (
        "You must respond with a single valid JSON object only. "
        "Do not include markdown code fences, explanations, or any text outside the JSON."
    )
    if schema is not None:
        try:
            schema_str = json.dumps(schema, ensure_ascii=False)
        except Exception:
            schema_str = str(schema)
        return f"{base} The JSON must conform to the following JSON schema:\n{schema_str}"
    return base


_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def _strip_json_fences(text: Any) -> Any:
    """Removes markdown ```json fences if the entire payload is fenced."""
    if not isinstance(text, str):
        return text
    match = _JSON_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


class _FreeLLMAPIModels:
    """Mimics the `client.models` namespace of the google-genai SDK."""

    def __init__(self, client: "FreeLLMAPIClient"):
        self._client = client

    def generate_content(self, model: str, contents: Any, config: Any = None) -> FreeLLMAPIResponse:
        client = self._client

        system_instruction = _cfg_get(config, "system_instruction")
        temperature = _cfg_get(config, "temperature")
        max_output_tokens = _cfg_get(config, "max_output_tokens")
        response_mime_type = _cfg_get(config, "response_mime_type")
        response_schema = _cfg_get(config, "response_schema")
        wants_json = response_mime_type == "application/json"

        messages = _contents_to_messages(contents)

        system_text = _system_instruction_to_text(system_instruction)
        if wants_json:
            schema = _extract_json_schema(response_schema) if response_schema is not None else None
            json_note = _build_json_instruction(schema)
            system_text = f"{system_text}\n\n{json_note}" if system_text else json_note
        if system_text:
            messages.insert(0, {"role": "system", "content": system_text})

        payload: dict = {"model": model, "messages": messages}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_output_tokens is not None:
            payload["max_tokens"] = max_output_tokens
        if wants_json:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {client.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{client.base_url}/chat/completions"

        resp = requests.post(url, headers=headers, json=payload, timeout=120)

        # Some backends reject response_format; retry once without it.
        if resp.status_code == 400 and "response_format" in (resp.text or "") and "response_format" in payload:
            payload = {k: v for k, v in payload.items() if k != "response_format"}
            resp = requests.post(url, headers=headers, json=payload, timeout=120)

        if not (200 <= resp.status_code < 300):
            raise RuntimeError(f"FreeLLMAPI HTTP {resp.status_code}: {resp.text[:500]}")

        try:
            resp_json = resp.json()
            text = resp_json["choices"][0]["message"]["content"]
        except Exception as e:
            raise RuntimeError(f"FreeLLMAPI returned malformed response: {e}") from e

        if wants_json:
            text = _strip_json_fences(text)

        return FreeLLMAPIResponse(text=text, model=resp_json.get("model") or model)


class FreeLLMAPIClient:
    """Minimal OpenAI-compatible client for the local FreeLLMAPI gateway."""

    def __init__(self, api_key: str, base_url: Optional[str] = None):
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.models = _FreeLLMAPIModels(self)


def get_gemini_client(api_key: Optional[str] = None, base_url: Optional[str] = None) -> Any:
    """
    Initializes and returns a FreeLLMAPIClient with automatic decryption from config.
    Returns None if no valid API key is available.
    """
    raw_key = api_key or os.getenv("FREELLMAPI_KEY") or os.getenv("GEMINI_API_KEY")
    if not raw_key or str(raw_key).strip() in ("", "Your_GEMINI_API_KEY_Here"):
        return None

    try:
        from core.config import decrypt_value
        decrypted_key = decrypt_value(raw_key)
    except Exception:
        decrypted_key = raw_key

    if not decrypted_key or str(decrypted_key).strip() in ("", "Your_GEMINI_API_KEY_Here"):
        return None

    try:
        return FreeLLMAPIClient(api_key=decrypted_key, base_url=base_url)
    except Exception as e:
        logger.warning(f"Failed to initialize FreeLLMAPIClient: {e}")
        return None


def resolve_model_cascade(
    preferred_model: Optional[str] = None,
    models_to_try: Optional[List[str]] = None,
) -> List[str]:
    """Resolves an ordered, de-duplicated list of models to attempt."""
    if models_to_try:
        cascade = list(models_to_try)
    else:
        primary = preferred_model
        if primary in (None, "gemini-flash-lite-latest"):
            primary = DEFAULT_MODEL
        cascade = [primary, DEFAULT_MODEL, FALLBACK_MODEL]

    # De-duplicate while preserving order
    seen = set()
    result = []
    for m in cascade:
        if m and m not in seen:
            seen.add(m)
            result.append(m)
    return result


def _prepare_call_config(model_name: str, config: Any) -> Any:
    """Ensures models with reasoning capabilities (like gemini-2.5-flash) do not exhaust max_output_tokens on thinking."""
    if not config or "2.5-flash" not in model_name:
        return config

    try:
        import copy
        from google.genai import types
        # If thinking_config is not explicitly configured, disable thinking budget to prevent truncation
        if hasattr(config, "thinking_config") and config.thinking_config is None:
            config_copy = copy.copy(config)
            config_copy.thinking_config = types.ThinkingConfig(thinking_budget=0)
            return config_copy
    except Exception:
        pass
    return config


def generate_content_resilient(
    contents: Any,
    config: Any = None,
    client: Any = None,
    preferred_model: Optional[str] = None,
    models_to_try: Optional[List[str]] = None,
    max_retries_per_model: int = 2,
    base_delay: float = 1.0,
) -> Tuple[Any, str]:
    """
    Executes content generation across a tiered model cascade with exponential backoff and jitter.

    Returns:
        (response, model_name) on success.
    Raises:
        RuntimeError: if no client is available or all models and retries are exhausted.
    """
    active_client = client if client is not None else get_gemini_client()
    if active_client is None:
        raise RuntimeError("FreeLLMAPI client is not initialized or FREELLMAPI_KEY/GEMINI_API_KEY is missing.")

    cascade = resolve_model_cascade(
        preferred_model=preferred_model,
        models_to_try=models_to_try,
    )

    last_error: Optional[Exception] = None

    for model_name in cascade:
        call_config = _prepare_call_config(model_name, config)
        for attempt in range(max_retries_per_model):
            try:
                response = active_client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=call_config,
                )
                return response, model_name
            except Exception as e:
                last_error = e
                if is_retryable_gemini_error(e):
                    if attempt < max_retries_per_model - 1:
                        jitter = random.uniform(0.1, 0.4)
                        wait_time = (base_delay * (2 ** attempt)) + jitter
                        logger.warning(
                            f"FreeLLMAPI rate limit or transient issue on {model_name} "
                            f"(attempt {attempt + 1}/{max_retries_per_model}): {e}. Retrying in {wait_time:.2f}s..."
                        )
                        time.sleep(wait_time)
                        continue
                    else:
                        logger.warning(
                            f"Exhausted {max_retries_per_model} attempts on {model_name} ({e}). "
                            "Failing over to next model in cascade..."
                        )
                        break
                else:
                    logger.warning(
                        f"Non-retryable or fatal error on model {model_name}: {e}. "
                        "Failing over to next model if available..."
                    )
                    break

    raise RuntimeError(
        f"All FreeLLMAPI models exhausted ({cascade}). Last error: {last_error}"
    ) from last_error
