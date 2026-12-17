"""RAG answer endpoint."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..models import AnswerRequest, AnswerResponse
from ..services import retrieval
from ..services.answer import answer_question
from ..services.llm import LLMUnavailable
from .serializers import get_kb_or_404

router = APIRouter(tags=["answer"])


@router.post("/answer", response_model=AnswerResponse)
def answer(payload: AnswerRequest) -> dict:
    get_kb_or_404(payload.kb_id)
    try:
        return answer_question(
            payload.kb_id,
            payload.query,
            top_k=payload.top_k,
            mode=payload.mode,
            min_score=payload.min_score,
            relative_cutoff=payload.relative_cutoff,
        )
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except retrieval.IndexMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
