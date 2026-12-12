import os
import json
import pytest
from unittest.mock import MagicMock, patch

from core.gemini_client import (
    is_retryable_gemini_error,
    resolve_model_cascade,
    get_gemini_client,
    generate_content_resilient,
    DEFAULT_MODEL,
    FALLBACK_MODEL,
    FreeLLMAPIClient,
    FreeLLMAPIResponse,
)


def test_is_retryable_gemini_error():
    assert is_retryable_gemini_error(Exception("429 ResourceExhausted")) is True
    assert is_retryable_gemini_error(Exception("Quota exceeded for quota metric")) is True
    assert is_retryable_gemini_error(Exception("503 UNAVAILABLE: high demand")) is True
    assert is_retryable_gemini_error(Exception("WinError 10054 Connection reset")) is True
    assert is_retryable_gemini_error(Exception("500 Internal Server Error")) is True
    assert is_retryable_gemini_error(Exception("502 Bad Gateway")) is True
    assert is_retryable_gemini_error(Exception("504 Gateway Timeout")) is True
    assert is_retryable_gemini_error(Exception("connection error")) is True
    assert is_retryable_gemini_error(ValueError("Invalid argument: prompt is required")) is False


def test_resolve_model_cascade():
    # When both DEFAULT_MODEL and FALLBACK_MODEL are 'auto', cascade should be ['auto']
    cascade = resolve_model_cascade()
    assert cascade[0] == DEFAULT_MODEL
    if DEFAULT_MODEL == FALLBACK_MODEL == "auto":
        assert cascade == ["auto"]
    else:
        assert FALLBACK_MODEL in cascade

    custom_cascade = resolve_model_cascade(preferred_model="gemini-custom-model")
    assert custom_cascade[0] == "gemini-custom-model"
    assert FALLBACK_MODEL in custom_cascade

    fallback_preferred = resolve_model_cascade(preferred_model=FALLBACK_MODEL)
    if DEFAULT_MODEL == FALLBACK_MODEL == "auto":
        assert fallback_preferred == ["auto"]
    else:
        assert fallback_preferred == [FALLBACK_MODEL, DEFAULT_MODEL]

    explicit = resolve_model_cascade(models_to_try=["model-a", "model-b"])
    assert explicit == ["model-a", "model-b"]


def test_generate_content_resilient_success_first_try():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = '{"status": "ok"}'
    mock_client.models.generate_content.return_value = mock_response

    resp, model_used = generate_content_resilient(
        contents="Hello",
        client=mock_client,
        preferred_model="gemini-flash-lite-latest",  # legacy model maps to DEFAULT_MODEL
        base_delay=0.01,
    )

    assert resp == mock_response
    # Legacy preferred_model maps to DEFAULT_MODEL
    assert model_used == DEFAULT_MODEL
    mock_client.models.generate_content.assert_called_once()
    assert mock_client.models.generate_content.call_args[1]["model"] == DEFAULT_MODEL


def test_generate_content_resilient_falls_back_on_quota():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = '{"status": "success from fallback"}'

    def mock_generate(model, contents, config=None):
        if model == DEFAULT_MODEL:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limit exceeded")
        return mock_response

    mock_client.models.generate_content.side_effect = mock_generate

    resp, model_used = generate_content_resilient(
        contents="Test prompt",
        client=mock_client,
        preferred_model="gemini-flash-lite-latest",
        models_to_try=[DEFAULT_MODEL, "nemotron-3.5-lightning"],
        max_retries_per_model=2,
        base_delay=0.01,
    )

    assert resp == mock_response
    assert model_used == "nemotron-3.5-lightning"
    # Primary model called max_retries (2 times) + secondary model called 1 time = 3 calls
    assert mock_client.models.generate_content.call_count == 3


def test_generate_content_resilient_all_models_exhausted():
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("429 Quota exhausted")

    with pytest.raises(RuntimeError) as exc_info:
        generate_content_resilient(
            contents="Test prompt",
            client=mock_client,
            models_to_try=["model-1", "model-2"],
            max_retries_per_model=1,
            base_delay=0.01,
        )

    assert "All FreeLLMAPI models exhausted" in str(exc_info.value)
    assert "Quota exhausted" in str(exc_info.value)


def test_generate_content_resilient_missing_client():
    with patch("core.gemini_client.get_gemini_client", return_value=None):
        with pytest.raises(RuntimeError) as exc_info:
            generate_content_resilient(
                contents="Test prompt",
                client=None,
            )
        assert "not initialized" in str(exc_info.value)


def test_get_gemini_client_missing_key():
    with patch.dict(os.environ, {"FREELLMAPI_KEY": "", "GEMINI_API_KEY": ""}, clear=True):
        client = get_gemini_client(api_key="")
        assert client is None


def test_freellmapi_client_sends_bearer_auth():
    """Unit test: FreeLLMAPIClient sends Authorization: Bearer to correct endpoint with model='auto'."""
    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"choices": [{"message": {"content": "hello"}}], "model": "auto"}
        mock_post.return_value = mock_resp

        client = FreeLLMAPIClient(api_key="test-key", base_url="http://127.0.0.1:31415/v1")
        response = client.models.generate_content(model="auto", contents="test prompt")

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        assert args[0] == "http://127.0.0.1:31415/v1/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert kwargs["json"]["model"] == "auto"
        assert response.text == "hello"
        assert response.model == "auto"


def test_freellmapi_client_injects_response_schema_json_instructions():
    """Unit test: response_schema is converted to JSON schema and injected into system message."""
    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"choices": [{"message": {"content": '{"result": 1}'}}], "model": "auto"}
        mock_post.return_value = mock_resp

        client = FreeLLMAPIClient(api_key="test-key", base_url="http://127.0.0.1:31415/v1")

        class MockConfig:
            response_mime_type = "application/json"
            response_schema = type("Schema", (), {"model_json_schema": lambda self: {"type": "object", "properties": {"result": {"type": "integer"}}}})()
            system_instruction = "You are a helpful assistant."
            temperature = None
            max_output_tokens = None

        response = client.models.generate_content(model="auto", contents="test", config=MockConfig())

        mock_post.assert_called_once()
        _, kwargs = mock_post.call_args
        messages = kwargs["json"]["messages"]
        # System message should contain schema instruction
        assert messages[0]["role"] == "system"
        assert "application/json" not in str(messages)
        assert "result" in messages[0]["content"]
        assert response.text == '{"result": 1}'


def test_freellmapi_client_strips_json_fences():
    """Unit test: markdown ```json fences are stripped from response when response_mime_type is application/json."""
    with patch("requests.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"choices": [{"message": {"content": '```json\n{"result": 1}\n```'}}], "model": "auto"}
        mock_post.return_value = mock_resp

        client = FreeLLMAPIClient(api_key="test-key", base_url="http://127.0.0.1:31415/v1")

        class MockConfig:
            response_mime_type = "application/json"
            response_schema = None
            system_instruction = None
            temperature = None
            max_output_tokens = None

        response = client.models.generate_content(model="auto", contents="test", config=MockConfig())

        assert response.text == '{"result": 1}'
        assert "```" not in response.text
