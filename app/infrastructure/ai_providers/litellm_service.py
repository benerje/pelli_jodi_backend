import asyncio
import json
import logging
from types import SimpleNamespace

from app.core.config import get_settings
from app.core.exceptions import DomainError

# LiteLLM is not bundled in the Cloudflare Workers runtime (huge dependency tree / native deps).
# When it is unavailable, the OpenAI-compatible HTTP endpoints are called directly with fetch.
try:
    import litellm
except ImportError:  # pragma: no cover - Worker runtime without litellm
    litellm = None

logger = logging.getLogger(__name__)


class AIProviderError(DomainError):
    def __init__(self, message: str = 'AI provider is temporarily unavailable.'):
        super().__init__('ai_provider_error', message, 503)


def require_llm_config() -> None:
    settings = get_settings()
    if not settings.llm_api_key:
        raise DomainError('ai_not_configured', 'AI provider credentials are not configured.', 503)


def candidate_models() -> list[str]:
    settings = get_settings()
    fallbacks = [model.strip() for model in (settings.llm_fallback_models or '').split(',') if model.strip()]
    return [settings.llm_model, *fallbacks]


def _api_root() -> str:
    settings = get_settings()
    return (settings.llm_api_base or 'https://api.openai.com/v1').rstrip('/')


def _provider_model(model: str) -> str:
    """Strip the configured provider prefix (e.g. ``openai/gpt-4o-mini`` -> ``gpt-4o-mini``)."""
    settings = get_settings()
    prefix = f'{settings.llm_provider}/'
    return model[len(prefix) :] if settings.llm_provider and model.startswith(prefix) else model


def _response_view(payload: dict):
    usage = payload.get('usage') if isinstance(payload, dict) else None
    usage_view = SimpleNamespace(
        prompt_tokens=int((usage or {}).get('prompt_tokens', 0) or 0),
        completion_tokens=int((usage or {}).get('completion_tokens', 0) or 0),
        total_tokens=int((usage or {}).get('total_tokens', 0) or 0),
    )
    return SimpleNamespace(usage=usage_view, _hidden_params={'response_cost': 0})


async def _worker_post(url: str, payload: dict) -> tuple[int, dict]:
    from app.infrastructure.worker_compat import fetch_json

    settings = get_settings()
    headers = {'Authorization': f'Bearer {settings.llm_api_key}'}
    attempts = max(1, 1 + int(settings.llm_max_retries or 0))
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            status, data = await fetch_json(
                'POST',
                url,
                headers=headers,
                json_body=payload,
                timeout=float(settings.llm_timeout_seconds or 20),
            )
            if status >= 400:
                raise OSError(f'AI provider returned HTTP {status}')
            if not isinstance(data, dict):
                raise ValueError('AI provider returned a non-JSON response')
            return status, data
        except Exception as exc:  # noqa: BLE001 - retry transport/5xx errors
            last_exc = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(min(2.0, 0.25 * (attempt + 1)))
    raise OSError(f'AI provider request failed: {type(last_exc).__name__}') from last_exc


async def complete_json(*, system: str, prompt: str, operation: str) -> tuple[dict, dict]:
    require_llm_config()
    settings = get_settings()
    last_error: Exception | None = None
    for model in candidate_models():
        try:
            if litellm is not None:
                response = await litellm.acompletion(
                    model=model,
                    messages=[
                        {'role': 'system', 'content': system},
                        {'role': 'user', 'content': prompt},
                    ],
                    api_key=settings.llm_api_key,
                    api_base=settings.llm_api_base,
                    timeout=settings.llm_timeout_seconds,
                    num_retries=settings.llm_max_retries,
                    response_format={'type': 'json_object'},
                )
                content = response.choices[0].message.content
                return json.loads(content), {'response': response, 'model': model, 'operation': operation}
            _, payload = await _worker_post(
                f'{_api_root()}/chat/completions',
                {
                    'model': _provider_model(model),
                    'messages': [
                        {'role': 'system', 'content': system},
                        {'role': 'user', 'content': prompt},
                    ],
                    'response_format': {'type': 'json_object'},
                },
            )
            content = payload['choices'][0]['message']['content']
            return json.loads(content), {'response': _response_view(payload), 'model': model, 'operation': operation}
        except Exception as exc:  # noqa: BLE001 - try the next configured LLM model
            last_error = exc
            logger.warning('LLM completion failed for model %s: %s', model, type(exc).__name__)
    raise AIProviderError() from last_error


async def embed_texts(texts: list[str], operation: str) -> tuple[list[list[float]], dict]:
    require_llm_config()
    settings = get_settings()
    try:
        if litellm is not None:
            response = await litellm.aembedding(
                model=settings.embedding_model,
                input=texts,
                api_key=settings.llm_api_key,
                api_base=settings.llm_api_base,
                timeout=settings.llm_timeout_seconds,
                num_retries=settings.llm_max_retries,
            )
            embeddings = [item['embedding'] for item in response.data]
            return embeddings, {'response': response, 'model': settings.embedding_model, 'operation': operation}
        _, payload = await _worker_post(
            f'{_api_root()}/embeddings',
            {'model': _provider_model(settings.embedding_model), 'input': texts},
        )
        items = sorted(payload.get('data', []), key=lambda item: item.get('index', 0))
        embeddings = [item['embedding'] for item in items]
        return embeddings, {
            'response': _response_view(payload),
            'model': settings.embedding_model,
            'operation': operation,
        }
    except Exception as exc:  # provider SDK raises varied transport/API errors
        raise AIProviderError('Embedding provider is temporarily unavailable.') from exc
