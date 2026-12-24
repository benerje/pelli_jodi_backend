import logging

import litellm

from app.core.config import get_settings
from app.core.exceptions import DomainError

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


async def complete_json(*, system: str, prompt: str, operation: str) -> tuple[dict, dict]:
    require_llm_config()
    settings = get_settings()
    last_error: Exception | None = None
    for model in candidate_models():
        try:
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
            import json

            return json.loads(content), {'response': response, 'model': model, 'operation': operation}
        except Exception as exc:  # noqa: BLE001 - try the next configured LLM model
            last_error = exc
            logger.warning('LLM completion failed for model %s: %s', model, type(exc).__name__)
    raise AIProviderError() from last_error


async def embed_texts(texts: list[str], operation: str) -> tuple[list[list[float]], dict]:
    require_llm_config()
    settings = get_settings()
    try:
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
    except Exception as exc:  # provider SDK raises varied transport/API errors
        raise AIProviderError('Embedding provider is temporarily unavailable.') from exc
