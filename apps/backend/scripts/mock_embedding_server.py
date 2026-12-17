"""Tiny OpenAI-compatible embeddings + rerank mock for Phase 0 smoke tests.

Run with the system Python (stdlib only):

    python scripts/mock_embedding_server.py --port 18081

It does not use a real model.  Vectors are deterministic feature hashes, which
is enough to validate the desktop -> external API -> Chroma -> retrieve path
without downloading model weights or leaking documents to a third party.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIM = 512
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text or "")


def embed(text: str, dim: int = DIM) -> list[float]:
    vector = [0.0] * dim
    tokens = tokenize(text)
    if not tokens:
        return vector
    for token, count in Counter(tokens).items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign * (1.0 + math.log(count))
    norm = math.sqrt(sum(value * value for value in vector))
    if norm:
        vector = [value / norm for value in vector]
    return vector


def lexical_score(query: str, text: str) -> float:
    query_tokens = set(tokenize(query))
    if not query_tokens:
        return 0.0
    text_tokens = set(tokenize(text))
    overlap = len(query_tokens & text_tokens) / len(query_tokens)
    return round(min(1.0, 0.05 + overlap * 0.95), 6)


class Handler(BaseHTTPRequestHandler):
    server_version = "lamplume-mock/0.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        print(f"[mock] {self.command} {self.path} {fmt % args}", flush=True)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in {"/health", "/v1/health"}:
            self._json(200, {"status": "ok", "dim": DIM})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid json"})
            return

        path = self.path.rstrip("/")
        if path in {"/v1/embeddings", "/embeddings"}:
            raw_input = payload.get("input", [])
            texts = [raw_input] if isinstance(raw_input, str) else list(raw_input)
            data = [
                {"object": "embedding", "index": index, "embedding": embed(str(text))}
                for index, text in enumerate(texts)
            ]
            self._json(
                200,
                {
                    "object": "list",
                    "data": data,
                    "model": payload.get("model", "mock-embedding"),
                    "usage": {"prompt_tokens": sum(len(tokenize(str(t))) for t in texts)},
                },
            )
            return

        if path in {"/v1/rerank", "/rerank"}:
            query = str(payload.get("query", ""))
            documents = [str(document) for document in payload.get("documents", [])]
            results = [
                {"index": index, "relevance_score": lexical_score(query, document)}
                for index, document in enumerate(documents)
            ]
            results.sort(key=lambda item: item["relevance_score"], reverse=True)
            self._json(200, {"results": results, "model": payload.get("model", "mock-rerank")})
            return

        if path in {"/v1/chat/completions", "/chat/completions"}:
            messages = payload.get("messages", [])
            user_text = messages[-1].get("content", "") if messages else ""
            system_text = messages[0].get("content", "") if messages else ""
            if "RAG 答案评审员" in system_text:
                content = json.dumps(
                    {"correct": 1, "faithful": 1, "cited": 1, "reason": "mock judge"},
                    ensure_ascii=False,
                )
            elif "检索查询改写助手" in system_text:
                match = re.search(r"当前问题：(.+)", user_text)
                content = match.group(1).strip() if match else user_text[:120]
            else:
                content = f"mock answer: {user_text[:120]}"
            self._json(
                200,
                {
                    "id": f"mock-{int(time.time() * 1000)}",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )
            return

        self._json(404, {"error": "not found"})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18081)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock model API listening on http://{args.host}:{args.port}/v1 (dim={DIM})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
