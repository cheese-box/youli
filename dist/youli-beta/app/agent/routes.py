import hashlib
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.agent.contracts import ApprovalInput, ModelConfigInput, UserMessage

router = APIRouter(prefix="/api/agent")


@router.get("/config")
def config(request: Request):
    return request.app.state.agent.settings.public()


@router.post("/config/reload")
def reload_config(request: Request):
    return request.app.state.agent.reload_settings()


@router.post("/config")
def save_config(payload: ModelConfigInput, request: Request):
    return request.app.state.agent.save_model_config(payload.model_dump())


@router.get("/conversations")
def conversations(request: Request):
    return request.app.state.agent.repo.list_conversations()


@router.post("/conversations", status_code=202)
def create_conversation(payload: UserMessage, request: Request):
    return request.app.state.agent.create(payload.message)


@router.get("/conversations/{conversation_id}")
def conversation_detail(conversation_id: str, request: Request):
    return request.app.state.agent.detail(conversation_id)


@router.post("/conversations/{conversation_id}/messages", status_code=202)
def send_message(conversation_id: str, payload: UserMessage, request: Request):
    return request.app.state.agent.submit(conversation_id, payload.message)


@router.post("/conversations/{conversation_id}/retry", status_code=202)
def retry(conversation_id: str, request: Request):
    return request.app.state.agent.submit(conversation_id)


@router.post("/conversations/{conversation_id}/approvals", status_code=202)
def approve(conversation_id: str, payload: ApprovalInput, request: Request):
    return request.app.state.agent.approve(conversation_id, payload.request_id, payload.approved)


@router.post("/conversations/{conversation_id}/stop")
def stop(conversation_id: str, request: Request):
    return request.app.state.agent.stop(conversation_id)


@router.get("/conversations/{conversation_id}/evidence/{ident}")
def evidence(conversation_id: str, ident: str, request: Request):
    agent = request.app.state.agent
    items = agent.detail(conversation_id)["evidence"]
    item = next((e for e in items if e["id"] == ident), None)
    if not item:
        raise HTTPException(404, "未找到本案证据")
    path = agent.directory / "evidence" / conversation_id / (ident + ".png")
    image = path.read_bytes() if path.is_file() else b""
    if not image or hashlib.sha256(image).hexdigest() != item["sha256"]:
        raise HTTPException(409, "证据缺失或内容已变化")
    return Response(image, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/library/{kind}")
def library(kind: str, request: Request):
    kb = request.app.state.agent.knowledge
    if kind == "laws":
        books = {
            record["id"]: dict(record, book=book, number=number)
            for (book, number), record in kb.articles.items()
            if str(number).isdigit()
        }
        return {"records": list(books.values()), "warning": kb.corpus_warning}
    if kind != "cases":
        raise HTTPException(404, "没有该资料库")
    path = Path(__file__).resolve().parents[1] / "data" / "consumer_cases.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    ids = {row["id"] for row in records}
    for row in kb.rows:
        if row["kind"] == "case" and row["id"] not in ids:
            records.append(
                dict(
                    row,
                    kind=row["case_kind"],
                    facts=row["content"],
                    verification=row["applicability"],
                )
            )
    return {"records": records, "warning": ""}
