"""OpenAI-compatible LLM client (llama.cpp, vLLM, Ollama, DashScope, ...)."""

from __future__ import annotations

import logging
from functools import lru_cache
from urllib.parse import urlparse

from ..config import get_settings

logger = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    """The LLM endpoint is missing or the request failed."""


def _normalise_base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.hostname in {"0.0.0.0", "::"}:
        # 0.0.0.0 is a bind address, not a connect address
        url = url.replace("0.0.0.0", "127.0.0.1")
        parsed = urlparse(url)
    if not parsed.path or parsed.path == "/":
        url += "/v1"
    return url.rstrip("/")


class LLMClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 120.0,
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> None:
        self.base_url = _normalise_base_url(base_url)
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.temperature = temperature

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> str:
        if not self.base_url:
            raise LLMUnavailable("未配置 LAMPLUME_LLM_BASE_URL")

        import httpx

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self.max_tokens if max_tokens is None else max_tokens,
            "stream": False,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(
                    f"{self.base_url}/chat/completions", headers=headers, json=payload
                )
                response.raise_for_status()
                data = response.json()
        except Exception as exc:  # noqa: BLE001 - surfaced as a 503 by the API
            raise LLMUnavailable(f"LLM 调用失败：{exc}") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMUnavailable("LLM 返回格式无法识别") from exc
        return str(content).strip()


@lru_cache(maxsize=1)
def get_llm() -> LLMClient:
    settings = get_settings()
    if not settings.llm_base_url:
        raise LLMUnavailable("未配置 LAMPLUME_LLM_BASE_URL，无法生成回答")
    return LLMClient(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout,
        max_tokens=settings.llm_max_tokens,
        temperature=settings.llm_temperature,
    )


def llm_info() -> dict[str, object]:
    settings = get_settings()
    return {
        "configured": bool(settings.llm_base_url),
        "model": settings.llm_model,
        "base_url": _normalise_base_url(settings.llm_base_url) if settings.llm_base_url else "",
    }
