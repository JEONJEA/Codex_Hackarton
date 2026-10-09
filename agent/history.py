"""사용자가 화면에서 주고받은 상담 기록. 그래프 체크포인트와 별도로 보관한다."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from pymongo import AsyncMongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from .config import MONGODB_DATABASE, MONGODB_URI


def user_message(content: str) -> dict:
    return {"id": uuid.uuid4().hex, "role": "user", "content": content,
            "created_at": datetime.now(UTC), "attachments": []}


def initial_message(data: dict) -> str:
    lines = [f"브랜드: {data['brand']} · 제품: {data['category']}"]
    if data.get("error_code"):
        lines.append(f"에러코드: {data['error_code']}")
    lines.append(f"증상: {data.get('symptom') or '미입력'}")
    return "\n".join(lines)


class MongoHistory:
    def __init__(self, database: Any):
        self.collection = database["conversations"]

    async def reserve(self, thread_id: str) -> bool:
        """미사용 상담 ID를 확보한다. 기존 기록은 덮어쓰지 않는다."""
        now = datetime.now(UTC)
        try:
            await self.collection.insert_one({
                "_id": thread_id, "title": "새 상담", "input": None,
                "messages": [], "status": "new", "decision": None,
                "created_at": now, "updated_at": now,
            })
        except DuplicateKeyError:
            return False
        return True

    async def start(self, thread_id: str, data: dict) -> bool:
        title = f"{data['brand']} {data['category']}"
        if data.get("error_code"):
            title += f" {data['error_code']}"
        elif data.get("symptom"):
            title += " · " + " ".join(data["symptom"].split())[:45]
        result = await self.collection.update_one(
            {"_id": thread_id, "status": "new", "input": None},
            {"$set": {"title": title, "input": data, "status": "processing",
                      "updated_at": datetime.now(UTC)},
             "$push": {"messages": user_message(initial_message(data))}},
        )
        return result.modified_count == 1

    async def begin_reply(self, thread_id: str, content: str, *, expected_status: str = "question") -> bool:
        if expected_status not in {"question", "done"}:
            return False
        result = await self.collection.update_one(
            {"_id": thread_id, "status": expected_status},
            {"$set": {"status": "processing", "updated_at": datetime.now(UTC)},
             "$push": {"messages": user_message(content)}},
        )
        return result.modified_count == 1

    async def finish(self, thread_id: str, *, content: str, status: str,
                     decision: str | None, attachments: list[dict]) -> dict:
        now = datetime.now(UTC)
        message = {"id": uuid.uuid4().hex, "role": "assistant", "content": content,
                   "created_at": now, "attachments": attachments}
        doc = await self.collection.find_one_and_update(
            {"_id": thread_id},
            {"$push": {"messages": message},
             "$set": {"status": status, "decision": decision, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            raise RuntimeError("상담 기록이 없습니다.")
        return doc

    async def mark_error(self, thread_id: str) -> None:
        await self.collection.update_one(
            {"_id": thread_id},
            {"$set": {"status": "error", "updated_at": datetime.now(UTC)}},
        )

    async def get(self, thread_id: str) -> dict | None:
        return await self.collection.find_one({"_id": thread_id})

    async def list(self, *, offset: int, limit: int) -> tuple[list[dict], bool]:
        cursor = (self.collection.find({"input": {"$ne": None}}, {"messages": 0})
                  .sort([("updated_at", -1), ("_id", -1)]).skip(offset).limit(limit + 1))
        docs = await cursor.to_list(length=limit + 1)
        return docs[:limit], len(docs) > limit


@asynccontextmanager
async def mongo_history():
    client = AsyncMongoClient(MONGODB_URI, tz_aware=True, serverSelectionTimeoutMS=5000)
    try:
        try:
            await client.admin.command("ping")
        except PyMongoError:
            raise RuntimeError("MongoDB에 연결하지 못했습니다. MongoDB 실행 상태와 MONGODB_URI를 확인해주세요.") from None
        yield MongoHistory(client[MONGODB_DATABASE])
    finally:
        await client.close()
