"""ASGI guard applied before routing: bounded body size and bounded JSON nesting.

The body is read once (bounded), checked, then replayed byte-for-byte downstream, so
FastAPI/Pydantic still parse exactly the request the client sent. Requests without a body
(GET/DELETE) and non-HTTP scopes pass straight through.
"""

from __future__ import annotations

import json
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.limits import MAX_BODY_BYTES, MAX_JSON_DEPTH, json_depth_exceeds

BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


async def _reject(send: Send, status: int, detail: str) -> None:
    body = json.dumps(
        {"detail": detail, "errors": [{"path": "body", "message": detail}]}, ensure_ascii=False
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodyGuardMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = MAX_BODY_BYTES,
        max_depth: int = MAX_JSON_DEPTH,
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.max_depth = max_depth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: dict[bytes, Any] = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_bytes:
            await _reject(send, 413, f"请求体超过 {self.max_bytes} 字节上限")
            return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"") or b""
            total += len(chunk)
            if total > self.max_bytes:
                await _reject(send, 413, f"请求体超过 {self.max_bytes} 字节上限")
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        raw = b"".join(chunks)
        if raw and scope.get("method") in BODY_METHODS and json_depth_exceeds(raw, self.max_depth):
            await _reject(send, 422, f"JSON 嵌套超过 {self.max_depth} 层上限")
            return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
