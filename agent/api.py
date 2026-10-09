"""웹 서버: 진단 폼(/), 옵션(/options), 최초 진단(/diagnose), 추가 답변(/chat).

실행: uv run uvicorn agent.api:app --port 8000  →  http://localhost:8000
"""

from __future__ import annotations

import os
import uuid
import logging
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from time import perf_counter
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import PyMongoError

from .config import LLM_MODEL, REPORTS_DIR, ROOT
from .catalog import BRANDS, CATEGORIES, error_codes
from .graph import build_graph
from .history import mongo_history
from .retriever import LocalRetriever
from .schemas import Brand, Category, DiagnosisRequest
from .word_mcp import WordMCP

logger = logging.getLogger(__name__)


class SessionResponse(BaseModel):
    """선택적으로 미리 발급한 상담 ID. 첫 /diagnose 요청에 thread_id로 보낸다."""

    thread_id: str


class ChatRequest(BaseModel):
    """추가 질문의 답변 또는 진단 결과 이후의 후속 메시지."""
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    thread_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("message")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("추가 답변을 입력해주세요.")
        return value.strip()


class Attachment(BaseModel):
    """응답에 첨부된 파일. base64를 디코딩하면 원본 파일이다."""

    filename: str
    mime_type: str
    base64: str


class HistoryAttachment(BaseModel):
    filename: str
    mime_type: str
    url: str


class HistoryMessage(BaseModel):
    id: str
    role: str
    content: str
    created_at: datetime
    attachments: list[HistoryAttachment] = Field(default_factory=list)


class ConversationSummary(BaseModel):
    thread_id: str
    title: str
    input: dict | None
    status: str
    decision: str | None = None
    created_at: datetime
    updated_at: datetime


class ConversationDetail(ConversationSummary):
    messages: list[HistoryMessage]
    can_reply: bool


class ConversationList(BaseModel):
    conversations: list[ConversationSummary]
    has_more: bool


class ChatResponse(BaseModel):
    """status=question이면 message가 에이전트의 추가 질문, done이면 최종 답변이고 attachments에 진단 결과서가 들어 있다."""

    thread_id: str
    status: str
    message: str
    decision: str | None = None  # done일 때 SELF_FIX / AS_REQUIRED / UNDETERMINED (화면 배지용)
    attachments: list[Attachment] = Field(default_factory=list)
    conversation: ConversationDetail | None = None


def conversation_summary(doc: dict) -> dict:
    return {"thread_id": doc["_id"], **{key: doc.get(key) for key in
            ("title", "input", "status", "decision", "created_at", "updated_at")}}


def can_continue(doc: dict, snapshot: Any) -> bool:
    if doc["status"] == "question":
        return bool(snapshot.interrupts)
    return (doc["status"] == "done" and bool(snapshot.values.get("verdict"))
            and not snapshot.next and not snapshot.interrupts)


def conversation_detail(doc: dict, *, can_reply: bool) -> ConversationDetail:
    messages = []
    for message in doc["messages"]:
        attachments = [HistoryAttachment(
            filename=a["filename"], mime_type=a["mime_type"],
            url=f"/conversations/{quote(doc['_id'], safe='')}/attachments/{a['id']}",
        ) for a in message.get("attachments", [])]
        messages.append(HistoryMessage(**{k: message[k] for k in
                        ("id", "role", "content", "created_at")}, attachments=attachments))
    return ConversationDetail(**conversation_summary(doc), messages=messages, can_reply=can_reply)


def to_response(thread_id: str, message: AIMessage, decision: str | None) -> ChatResponse:
    """최종 AI 메시지를 텍스트 블록은 message로, file 블록은 attachments로 나눠 응답을 만든다."""
    files = [b for b in message.content if isinstance(b, dict) and b.get("type") == "file"]
    return ChatResponse(
        thread_id=thread_id,
        status="done",
        message=message.text,
        decision=decision,
        attachments=[Attachment(filename=f["filename"], mime_type=f["mime_type"], base64=f["base64"]) for f in files],
    )


@asynccontextmanager
async def real_graph():
    """실제 구성: 매뉴얼 색인을 맞추고(첫 실행이면 전체 임베딩, 이후엔 새 문서만), Word MCP 서버를 띄워
    gpt-5.4-mini + 매뉴얼 RAG로 그래프를 만든다. 서버 종료 시 Word MCP도 닫힌다."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    retriever = LocalRetriever()
    await retriever.sync()
    async with WordMCP() as word:
        llm = ChatOpenAI(model=LLM_MODEL)
        yield build_graph(llm, retriever, word, checkpointer=InMemorySaver())


def create_app(
    graph_context: Callable[[], AbstractAsyncContextManager[Any]] = real_graph,
    history_context: Callable[[], AbstractAsyncContextManager[Any]] = mongo_history,
) -> FastAPI:
    """그래프와 기록 저장소를 주입받는다. 실제 서버·목 서버 모두 MongoDB에 기록한다."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """서버가 떠 있는 동안 그래프(와 그에 딸린 Word MCP 서버 프로세스)를 유지한다."""
        async with history_context() as history:
            app.state.history = history
            app.state.in_flight = set()
            async with graph_context() as graph:
                app.state.graph = graph
                yield

    app = FastAPI(title="가전제품 고장 진단 Agent", lifespan=lifespan)
    # 테스트 페이지를 다른 주소(예: VS Code Live Server :5500)에서 열어도 호출되도록 허용한다.
    # 배포 시에는 CORS_ORIGINS에 실제 프론트 주소만 쉼표로 지정한다.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(PyMongoError)
    async def database_error(request: Request, exc: PyMongoError):
        logger.error("MongoDB 상담 기록 처리 실패: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={
            "detail": "상담 기록을 저장하거나 불러오지 못했습니다. MongoDB 연결을 확인해주세요.",
            "thread_id": getattr(request.state, "thread_id", None),
        })

    @app.post("/sessions", response_model=SessionResponse)
    async def create_session() -> SessionResponse:
        """MongoDB에 빈 상담 ID를 확보한다. 목록에는 최초 진단 이후 표시된다."""
        thread_id = uuid.uuid4().hex
        await app.state.history.reserve(thread_id)
        return SessionResponse(thread_id=thread_id)

    @app.get("/options")
    async def options(brand: Brand | None = None, category: Category | None = None) -> dict:
        return {"brands": BRANDS, "categories": CATEGORIES, "error_codes": error_codes(brand, category)}

    def response(thread_id: str, result: dict) -> ChatResponse:
        if interrupts := result.get("__interrupt__"):
            return ChatResponse(thread_id=thread_id, status="question", message=interrupts[0].value["question"])
        return to_response(thread_id, result["messages"][-1], result.get("verdict", {}).get("decision"))

    @app.get("/conversations", response_model=ConversationList)
    async def conversations(offset: int = Query(default=0, ge=0),
                            limit: int = Query(default=30, ge=1, le=100)) -> ConversationList:
        docs, has_more = await app.state.history.list(offset=offset, limit=limit)
        return ConversationList(conversations=[ConversationSummary(**conversation_summary(d)) for d in docs],
                                has_more=has_more)

    @app.get("/conversations/{thread_id}", response_model=ConversationDetail)
    async def conversation(thread_id: str) -> ConversationDetail:
        doc = await app.state.history.get(thread_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="상담 기록을 찾을 수 없습니다.")
        snapshot = await app.state.graph.aget_state({"configurable": {"thread_id": thread_id}})
        can_reply = can_continue(doc, snapshot)
        return conversation_detail(doc, can_reply=can_reply)

    @app.get("/conversations/{thread_id}/attachments/{attachment_id}")
    async def download_attachment(thread_id: str, attachment_id: str):
        doc = await app.state.history.get(thread_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="상담 기록을 찾을 수 없습니다.")
        attachment = next((a for m in doc["messages"] for a in m.get("attachments", [])
                           if a["id"] == attachment_id), None)
        if attachment is None:
            raise HTTPException(status_code=404, detail="결과서를 찾을 수 없습니다.")
        path = Path(attachment["path"]).resolve()
        if not path.is_relative_to(REPORTS_DIR.resolve()) or not path.is_file():
            raise HTTPException(status_code=404, detail="보관된 결과서 파일이 없습니다.")
        return FileResponse(path, media_type=attachment["mime_type"], filename=attachment["filename"])

    async def mark_error(thread_id: str):
        try:
            await app.state.history.mark_error(thread_id)
        except PyMongoError:
            logger.error("상담 오류 상태를 MongoDB에 기록하지 못했습니다.")

    async def run_and_record(thread_id: str, payload: Any, request: Request):
        request.state.thread_id = thread_id
        app.state.in_flight.add(thread_id)
        try:
            started = perf_counter()
            result = await app.state.graph.ainvoke(payload, {"configurable": {"thread_id": thread_id}})
            logger.info("Diagnosis duration_ms=%.0f", (perf_counter() - started) * 1000)
            reply = response(thread_id, result)
            attachments = [{"id": uuid.uuid4().hex, "filename": a.filename, "mime_type": a.mime_type,
                            "path": str(Path(result["report_path"]).resolve())}
                           for a in reply.attachments if result.get("report_path")]
            doc = await app.state.history.finish(thread_id, content=reply.message, status=reply.status,
                                                  decision=reply.decision, attachments=attachments)
            snapshot = await app.state.graph.aget_state({"configurable": {"thread_id": thread_id}})
            reply.conversation = conversation_detail(doc, can_reply=can_continue(doc, snapshot))
            return reply
        except PyMongoError:
            await mark_error(thread_id)
            raise
        except Exception:
            logger.exception("상담 처리 실패 thread_id=%s", thread_id)
            await mark_error(thread_id)
            return JSONResponse(status_code=500, content={
                "detail": "상담 처리에 실패했습니다. 입력한 내용은 상담 기록에 보관했습니다.",
                "thread_id": thread_id,
            })
        finally:
            app.state.in_flight.discard(thread_id)

    @app.post("/diagnose", response_model=ChatResponse)
    async def diagnose(req: DiagnosisRequest, request: Request) -> ChatResponse:
        """구조화된 폼 입력으로 새 상담을 시작한다. 기존 상담 상태가 있으면 새 ID를 발급한다."""
        graph = app.state.graph
        thread_id = req.thread_id or uuid.uuid4().hex
        data = req.model_dump(exclude={"thread_id"})
        # MongoDB 기록도 검사하므로 재시작 후 기존 ID가 전달돼도 이전 상담을 덮어쓰지 않는다.
        while True:
            snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
            if not snapshot.values and not snapshot.interrupts:
                existing = await app.state.history.get(thread_id)
                if existing is not None or await app.state.history.reserve(thread_id):
                    if await app.state.history.start(thread_id, data):
                        break
            thread_id = uuid.uuid4().hex
        return await run_and_record(thread_id, req.to_state(), request)

    @app.post("/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest, request: Request) -> ChatResponse:
        """추가 질문을 재개하거나 완료된 진단에 후속 메시지를 추가한다."""
        graph = app.state.graph
        thread_id = req.thread_id
        config = {"configurable": {"thread_id": thread_id}}

        if thread_id in app.state.in_flight:
            raise HTTPException(status_code=409, detail="이 상담의 답변을 처리 중입니다.")
        snapshot = await graph.aget_state(config)
        doc = await app.state.history.get(thread_id)
        if doc is None or not can_continue(doc, snapshot):
            raise HTTPException(status_code=409, detail="이 상담의 진행 상태를 이어갈 수 없습니다. 새 상담을 시작해주세요.")
        if not await app.state.history.begin_reply(thread_id, req.message, expected_status=doc["status"]):
            raise HTTPException(status_code=409, detail="이 상담에 답변할 수 없습니다. 상담 기록을 다시 열어주세요.")
        payload = (Command(resume=req.message) if snapshot.interrupts
                   else {"messages": [HumanMessage(req.message)], "followup": True})
        return await run_and_record(thread_id, payload, request)

    # 채팅 화면 (web/). API 경로를 먼저 등록한 뒤 마지막에 마운트해야 /chat이 가려지지 않는다
    return app


app = create_app()
