"""Embedding providers.

V1 targets OpenAI-compatible ``/embeddings`` endpoints (OpenAI, DashScope,
DeepSeek, Ollama, vLLM, ...).  The deterministic ``hash`` provider remains
available when explicitly selected for tests / offline development.  The
legacy ``sentence-transformers`` provider is kept for older installs but is
not accepted as a desktop V1 configuration.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import Counter
from functools import lru_cache
from typing import Callable

import numpy as np

from ..config import get_settings
from .text import tokenize

ProgressCallback = Callable[[int, int], None]

logger = logging.getLogger(__name__)

EMBEDDING_MISSING_ERROR = (
    "未配置 embedding：请填写 OpenAI 兼容的 Base URL 与模型名"
    "（LAMPLUME_EMBEDDING_BASE_URL / LAMPLUME_EMBEDDING_MODEL）"
)


class EmbeddingProvider:
    name = "base"
    model = "base"

    @property
    def signature(self) -> str:
        return f"{self.name}:{self.model}:{self.dim}"

    @property
    def dim(self) -> int:  # pragma: no cover - overridden
        raise NotImplementedError

    def embed_documents(
        self,
        texts: list[str],
        on_progress: ProgressCallback | None = None,
    ) -> np.ndarray:  # pragma: no cover
        raise NotImplementedError

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])[0]


class HashEmbedder(EmbeddingProvider):
    """Hashing trick over word / CJK n-gram tokens.

    Deterministic across processes (blake2b, not ``hash()``), so indexes stay
    valid after a restart.
    """

    name = "hash"

    def __init__(self, dim: int = 512) -> None:
        self._dim = dim
        self.model = f"hashing-{dim}"

    @property
    def dim(self) -> int:
        return self._dim

    def _vector(self, text: str) -> np.ndarray:
        vector = np.zeros(self._dim, dtype=np.float32)
        tokens = tokenize(text)
        if not tokens:
            return vector
        for token, count in Counter(tokens).items():
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 + np.log(count))
        norm = float(np.linalg.norm(vector))
        if norm:
            vector /= norm
        return vector

    def embed_documents(
        self,
        texts: list[str],
        on_progress: ProgressCallback | None = None,
    ) -> np.ndarray:
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float32)
        if on_progress:
            on_progress(0, len(texts))
        vectors = []
        for index, text in enumerate(texts, start=1):
            vectors.append(self._vector(text))
            if on_progress and (index % 64 == 0 or index == len(texts)):
                on_progress(index, len(texts))
        return np.vstack(vectors)


class SentenceTransformerEmbedder(EmbeddingProvider):
    name = "sentence-transformers"

    def __init__(self, model: str) -> None:
        self.model = model
        self._encoder = None

    def _load(self):
        if self._encoder is None:
            from sentence_transformers import SentenceTransformer

            logger.info("loading embedding model %s (first call may take a while)", self.model)
            self._encoder = SentenceTransformer(self.model)
        return self._encoder

    @property
    def dim(self) -> int:
        return int(self._load().get_sentence_embedding_dimension())

    def embed_documents(
        self,
        texts: list[str],
        on_progress: ProgressCallback | None = None,
    ) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        if on_progress:
            on_progress(0, len(texts))
        matrix = self._load().encode(
            texts,
            batch_size=32,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        if on_progress:
            on_progress(len(texts), len(texts))
        return np.asarray(matrix, dtype=np.float32)


class _InputTooLargeError(RuntimeError):
    """The embedding server rejected an input for exceeding its batch/context size."""


def _response_error_detail(response) -> str:
    """Best-effort extraction of an error message from an HTTP error response."""
    try:
        text = response.text
    except Exception:  # noqa: BLE001 - test doubles may not expose text
        return ""
    if not text:
        return ""
    detail = text.strip()
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 - non-JSON body
        return detail[:500]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, str):
            detail = error
        elif isinstance(error, dict) and isinstance(error.get("message"), str):
            detail = error["message"]
        elif isinstance(payload.get("detail"), str):
            detail = payload["detail"]
    return str(detail).strip()[:500]


_TOO_LARGE_PATTERN = re.compile(
    r"too large"
    r"|too many tokens"
    r"|batch size"
    r"|maximum context"
    r"|context (?:length|size)"
    r"|input (?:length|is too long)"
    r"|exceed\w*\s+(?:the\s+)?(?:max\w*\s+)?(?:token|context|batch|input|size|limit)"
)


def _is_input_too_large(response, detail: str) -> bool:
    if response.status_code not in {400, 413, 422, 500}:
        return False
    return bool(_TOO_LARGE_PATTERN.search(detail.lower()))


def _split_text_half(text: str) -> tuple[str, str]:
    """Split an over-long input near the middle, preferring a natural boundary."""
    middle = len(text) // 2
    for boundary in ("\n", " ", "\t"):
        index = text.rfind(boundary, max(1, middle // 2), middle + middle // 2)
        if index > 0:
            left, right = text[: index + 1], text[index + 1 :]
            if left.strip() and right.strip():
                return left, right
    return text[:middle], text[middle:]


class OpenAIEmbedder(EmbeddingProvider):
    name = "openai"

    def __init__(self, model: str, base_url: str, api_key: str) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._dim = 0

    @property
    def dim(self) -> int:
        # The dimension is discovered from the first successful API response
        # instead of trusting a configured guess.
        if self._dim <= 0:
            self._request(["dimension probe"])
        return self._dim

    def _post_batch(self, client, url: str, headers: dict, batch: list[str]):
        """POST one batch with retry/backoff for transient failures."""
        import httpx

        attempts = 3
        for attempt in range(attempts):
            try:
                response = client.post(
                    url,
                    headers=headers,
                    json={"model": self.model, "input": batch},
                )
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                detail = _response_error_detail(exc.response)
                if _is_input_too_large(exc.response, detail):
                    # Retrying or shrinking the batch cannot help a single
                    # over-long input; let the caller split it instead.
                    raise _InputTooLargeError(detail or f"HTTP {status}") from exc
                if status not in {429, 500, 502, 503, 504} or attempt == attempts - 1:
                    message = f"embedding 请求失败（HTTP {status}）"
                    if detail:
                        message += f"：{detail}"
                    raise RuntimeError(message) from exc
                retry_after = exc.response.headers.get("Retry-After") if exc.response.headers else None
                try:
                    wait = float(retry_after) if retry_after else 0.5 * (2**attempt)
                except ValueError:
                    wait = 0.5 * (2**attempt)
                time.sleep(min(wait, 8.0))
            except httpx.HTTPError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.5 * (2**attempt))
        raise RuntimeError("embedding 请求重试后仍失败")

    def _embed_batch(
        self, client, url: str, headers: dict, batch: list[str]
    ) -> list[list[float]]:
        """Embed one batch, shrinking it when the server rejects the input size."""
        try:
            payload = self._post_batch(client, url, headers, batch).json()
        except _InputTooLargeError as exc:
            if len(batch) > 1:
                middle = len(batch) // 2
                return self._embed_batch(client, url, headers, batch[:middle]) + self._embed_batch(
                    client, url, headers, batch[middle:]
                )
            text = batch[0]
            if len(text) <= 1:
                raise RuntimeError(f"embedding 输入超过服务端限制且无法拆分：{exc}") from exc
            left, right = _split_text_half(text)
            left_vector = self._embed_batch(client, url, headers, [left])[0]
            right_vector = self._embed_batch(client, url, headers, [right])[0]
            # Both halves describe the same chunk; pool them into one vector.
            return [[(a + b) / 2 for a, b in zip(left_vector, right_vector)]]

        data = sorted(payload.get("data") or [], key=lambda item: item.get("index", 0))
        if len(data) != len(batch):
            raise RuntimeError(f"embedding 返回数量不一致：期望 {len(batch)}，实际 {len(data)}")
        vectors: list[list[float]] = []
        for item in data:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list) or not vector:
                raise RuntimeError("embedding 返回了无效的向量")
            vectors.append(vector)
        return vectors

    def _request(
        self,
        texts: list[str],
        on_progress: ProgressCallback | None = None,
    ) -> np.ndarray:
        import httpx

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        vectors: list[list[float]] = []
        batch_size = 64
        url = f"{self.base_url}/embeddings"
        with httpx.Client(timeout=120.0) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                vectors.extend(self._embed_batch(client, url, headers, batch))
                if on_progress:
                    on_progress(min(start + batch_size, len(texts)), len(texts))
        matrix = np.asarray(vectors, dtype=np.float32)
        if matrix.ndim != 2 or matrix.shape[0] != len(texts) or matrix.shape[1] <= 0:
            raise RuntimeError("embedding 返回了无效的向量矩阵")
        dim = int(matrix.shape[1])
        if self._dim and dim != self._dim:
            raise RuntimeError(f"embedding 维度不一致：之前为 {self._dim}，本次为 {dim}")
        self._dim = dim
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms

    def embed_documents(
        self,
        texts: list[str],
        on_progress: ProgressCallback | None = None,
    ) -> np.ndarray:
        if not texts:
            dim = self._dim or get_settings().embedding_dim
            return np.zeros((0, dim), dtype=np.float32)
        return self._request(texts, on_progress=on_progress)


def embedding_config_status() -> dict[str, object]:
    """Return the resolved provider and whether V1 startup is allowed."""
    settings = get_settings()
    raw = (settings.embedding_provider or "openai").lower()
    provider = "openai" if raw == "auto" else raw
    if provider == "hash":
        # Deterministic offline embedder used by tests / development.
        return {"provider": "hash", "configured": True, "error": None}
    if provider == "openai":
        configured = bool(settings.embedding_base_url and settings.embedding_model)
        return {
            "provider": "openai",
            "configured": configured,
            "error": None if configured else EMBEDDING_MISSING_ERROR,
        }
    if provider in {"sentence-transformers", "sentence_transformers", "st"}:
        return {
            "provider": "sentence-transformers",
            "configured": False,
            "error": "V1 仅支持 OpenAI 兼容 /embeddings 接口，请配置 LAMPLUME_EMBEDDING_PROVIDER=openai",
        }
    return {
        "provider": provider,
        "configured": False,
        "error": f"unknown embedding provider: {provider}",
    }


def embedding_configured() -> bool:
    return bool(embedding_config_status()["configured"])


def require_embedding_configured() -> None:
    status = embedding_config_status()
    if not status["configured"]:
        raise RuntimeError(str(status["error"] or EMBEDDING_MISSING_ERROR))


def configured_provider() -> str:
    """Resolved provider name, without loading any model."""
    status = embedding_config_status()
    return str(status["provider"])


def signature_parts(signature: str) -> tuple[str, str, int] | None:
    """Split ``provider:model:dim`` (model names may contain colons)."""
    if not signature or ":" not in signature:
        return None
    provider, rest = signature.split(":", 1)
    if ":" not in rest:
        return None
    model, raw_dim = rest.rsplit(":", 1)
    try:
        dim = int(raw_dim)
    except ValueError:
        return None
    if not provider or not model or dim <= 0:
        return None
    return provider, model, dim


@lru_cache(maxsize=1)
def get_embedder() -> EmbeddingProvider:
    settings = get_settings()
    provider = configured_provider()

    if provider == "hash":
        return HashEmbedder(settings.embedding_dim)
    if provider in {"sentence-transformers", "sentence_transformers", "st"}:
        return SentenceTransformerEmbedder(settings.embedding_model)
    if provider == "openai":
        if not settings.embedding_base_url or not settings.embedding_model:
            raise RuntimeError(EMBEDDING_MISSING_ERROR)
        return OpenAIEmbedder(
            model=settings.embedding_model,
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
        )
    raise RuntimeError(f"unknown embedding provider: {provider}")


def embedder_info() -> dict[str, object]:
    try:
        embedder = get_embedder()
        return {"name": embedder.name, "model": embedder.model, "signature": embedder.signature}
    except Exception as exc:  # pragma: no cover - configuration errors surface in /health
        return {"name": "unavailable", "model": "", "error": str(exc)}
