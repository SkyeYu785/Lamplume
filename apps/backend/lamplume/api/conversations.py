"""Persistent multi-turn conversations (web console QA)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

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

router = APIRouter(prefix="/conversations", tags=["conversations"])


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
