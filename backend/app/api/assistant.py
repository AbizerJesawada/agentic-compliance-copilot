from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.access import CurrentUser
from app.services.control_discovery import run_control_discovery
from app.services.rag_graph import run_rag_graph
from app.services.risk_graph import run_risk_graph
from app.services.risk_reports import save_risk_report
from app.services.assistant_router import classify_assistant_intent
from app.services.conversation_memory import (
    format_conversation_history,
    get_recent_conversation_messages,
    list_conversation_sessions,
    load_conversation,
    save_conversation_turn,
)
from app.services.user_feedback import (
    list_answer_feedback,
    save_answer_feedback,
)


router = APIRouter(prefix="/documents", tags=["Assistant"])


class AssistantQueryRequest(BaseModel):
    query: str = Field(max_length=8_000)
    top_k: int = Field(default=5, ge=1, le=50)
    session_id: str | None = None

class AnswerFeedbackRequest(BaseModel):
    session_id: str | None = None
    query: str
    helpful: bool
    comment: str | None = None


@router.post("/assistant/query")
def assistant_query(request: AssistantQueryRequest, user: CurrentUser):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Assistant query cannot be empty.",
        )

    previous_messages = []

    if request.session_id:
        try:
            previous_messages = get_recent_conversation_messages(
                session_id=request.session_id,
                owner=user["username"],
                limit=4,
            )
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail=str(error),
            )

    workflow_query = request.query

    if previous_messages:
        conversation_history = format_conversation_history(
            previous_messages
        )

        workflow_query = (
            f"Previous conversation:\n{conversation_history[-8_000:]}\n\n"
            f"Current user question: {request.query}"
        )

    routing = classify_assistant_intent(request.query)
    intent = routing["intent"]

    if intent == "question_answering":
        result = run_rag_graph(
            question=workflow_query,
            top_k=request.top_k,
        )
        result["question"] = request.query
        assistant_message = result["answer"]

    elif intent == "risk_analysis":
        result = run_risk_graph(
            query=workflow_query,
            top_k=request.top_k,
        )
        result["query"] = request.query
        save_risk_report(result, user["username"])
        assistant_message = result.get("risk_summary") or (
            "Compliance risk analysis completed."
        )

    else:
        result = run_control_discovery(
            query=request.query,
            retrieval_query=workflow_query,
            top_k=request.top_k,
        )

        control_names = [
            control["control_name"]
            for control in result["additional_controls"]
        ]

        assistant_message = (
            "Additional controls discovered: "
            + ", ".join(control_names)
            if control_names
            else "No additional controls were discovered."
        )
        if result["discovery_error"]:
            assistant_message = result["discovery_error"]

    if request.session_id:
        save_conversation_turn(
            session_id=request.session_id,
            query=request.query,
            answer=assistant_message,
            owner=user["username"],
        )

    return {
        "query": request.query,
        "session_id": request.session_id,
        "previous_message_count": len(previous_messages),
        "history_used": bool(previous_messages),
        "selected_workflow": intent,
        "routing_reason": routing["reason"],
        "result": result,
}

@router.post("/assistant/feedback")
def submit_answer_feedback(request: AnswerFeedbackRequest, user: CurrentUser):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Feedback query cannot be empty.",
        )

    saved_feedback = save_answer_feedback(
        session_id=request.session_id,
        query=request.query,
        helpful=request.helpful,
        owner=user["username"],
        comment=request.comment,
    )

    return {
        "message": "Answer feedback saved successfully.",
        "feedback": saved_feedback,
}

@router.get("/assistant/feedback")
def get_answer_feedback(user: CurrentUser, helpful: bool | None = None):
    feedback_entries = list_answer_feedback(
        user["username"], helpful=helpful, include_legacy=user["role"] == "admin",
    )

    return {
        "feedback_count": len(feedback_entries),
        "feedback": feedback_entries,
    }

@router.get("/assistant/sessions")
def get_conversation_sessions(user: CurrentUser):
    sessions = list_conversation_sessions(user["username"])

    return {
        "session_count": len(sessions),
        "sessions": sessions,
}

@router.get("/assistant/sessions/{session_id}")
def get_conversation_session(session_id: str, user: CurrentUser):
    try:
        messages = load_conversation(session_id, user["username"])
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    if not messages:
        raise HTTPException(
            status_code=404,
            detail="Conversation session was not found.",
        )

    return {
        "session_id": session_id,
        "message_count": len(messages),
        "messages": messages,
}
