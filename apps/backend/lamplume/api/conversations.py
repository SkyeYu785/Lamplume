"""Persistent multi-turn conversations (web console QA)."""

from __future__ import annotations

import json
import logging
from contextlib import aclosing

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ..models import (
    ConversationCreate,
    ConversationDetail,
    ConversationOut,
    ConversationUpdate,
    MessageCreate,
    MessageOut,
    SendMessageResponse,
)
from ..services import conversation as conversation_service
from ..services import retrieval
from ..services.llm import LLMUnavailable
from .serializers import (
    conversation_payload,
    get_kb_or_404,
    message_payload,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])


class ClosingStreamingResponse(StreamingResponse):
    """Close the SSE generator explicitly when the client disconnects."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                await aclose()


def _stream_event(event: dict) -> dict:
    """Serialize persisted rows in a final SSE event like the non-stream API."""
    if event.get("type") != "final":
        return event
    payload = dict(event)
    if isinstance(event.get("conversation"), dict):
        payload["conversation"] = conversation_payload(event["conversation"])
    if isinstance(event.get("user_message"), dict):
        payload["user_message"] = message_payload(event["user_message"])
    if isinstance(event.get("assistant_message"), dict):
        payload["assistant_message"] = message_payload(event["assistant_message"])
    return payload


@router.get("", response_model=list[ConversationOut])
def list_conversations(kb_id: str | None = None) -> list[dict]:
    if kb_id:
        get_kb_or_404(kb_id)
    rows = conversation_service.list_conversations(kb_id)
    return [conversation_payload(row) for row in rows]


@router.post("", response_model=ConversationOut, status_code=201)
def create_conversation(payload: ConversationCreate) -> dict:
    get_kb_or_404(payload.kb_id)
    row = conversation_service.create_conversation(payload.kb_id, payload.title)
    return conversation_payload(row)


@router.get("/{conversation_id}", response_model=ConversationDetail)
def get_conversation(conversation_id: str) -> dict:
    row = conversation_service.get_conversation(conversation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    messages = [message_payload(item) for item in conversation_service.list_messages(conversation_id)]
    return conversation_payload(row) | {"messages": messages}


@router.patch("/{conversation_id}", response_model=ConversationOut)
def update_conversation(conversation_id: str, payload: ConversationUpdate) -> dict:
    row = conversation_service.update_conversation(conversation_id, payload.title)
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return conversation_payload(row)


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str) -> None:
    if not conversation_service.delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="会话不存在")


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
def list_messages(conversation_id: str) -> list[dict]:
    if conversation_service.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return [message_payload(row) for row in conversation_service.list_messages(conversation_id)]


@router.post("/{conversation_id}/messages", response_model=SendMessageResponse)
def send_message(conversation_id: str, payload: MessageCreate) -> dict:
    try:
        result = conversation_service.send_message(conversation_id, payload)
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except retrieval.IndexMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {
        "conversation": conversation_payload(result["conversation"]),
        "user_message": message_payload(result["user_message"]),
        "assistant_message": message_payload(result["assistant_message"]),
    }


@router.post("/{conversation_id}/messages/stream")
async def stream_message(conversation_id: str, payload: MessageCreate) -> StreamingResponse:
    if conversation_service.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    async def event_stream():
        source = conversation_service.send_message_stream(conversation_id, payload)
        try:
            async with aclosing(source) as events:
                async for event in events:
                    yield f"data: {json.dumps(_stream_event(event), ensure_ascii=False)}\n\n"
        except LLMUnavailable as exc:
            yield f"data: {json.dumps({'type': 'error', 'status': 503, 'message': str(exc)}, ensure_ascii=False)}\n\n"
        except retrieval.IndexMismatch as exc:
            yield f"data: {json.dumps({'type': 'error', 'status': 409, 'message': str(exc)}, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001 - keep the event stream well-formed
            logger.exception("stream answer failed")
            yield f"data: {json.dumps({'type': 'error', 'status': 500, 'message': f'回答生成失败：{exc}'}, ensure_ascii=False)}\n\n"

    return ClosingStreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{conversation_id}/regenerate/stream")
async def regenerate_stream(conversation_id: str) -> StreamingResponse:
    if conversation_service.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not conversation_service.can_regenerate(conversation_id):
        raise HTTPException(status_code=400, detail="没有可重新生成的回答")

    async def event_stream():
        source = conversation_service.regenerate_last_stream(conversation_id)
        try:
            async with aclosing(source) as events:
                async for event in events:
                    yield f"data: {json.dumps(_stream_event(event), ensure_ascii=False)}\n\n"
        except LLMUnavailable as exc:
            yield f"data: {json.dumps({'type': 'error', 'status': 503, 'message': str(exc)}, ensure_ascii=False)}\n\n"
        except retrieval.IndexMismatch as exc:
            yield f"data: {json.dumps({'type': 'error', 'status': 409, 'message': str(exc)}, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001 - keep the event stream well-formed
            logger.exception("regenerate answer failed")
            yield f"data: {json.dumps({'type': 'error', 'status': 500, 'message': f'重新生成失败：{exc}'}, ensure_ascii=False)}\n\n"

    return ClosingStreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
