"""진단 결과서를 Word(.docx)로 만드는 외부 MCP 서버 클라이언트.

사용 서버: Office-Word-MCP-Server (https://github.com/GongRzhe/Office-Word-MCP-Server)
uvx로 별도 격리 환경에서 실행하므로 이 프로젝트 의존성과 섞이지 않는다.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Protocol

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from .config import REPORTS_DIR, WORD_MCP_ARGS, WORD_MCP_COMMAND

# 이 서버는 시작할 때 stdout에 안내 문구를 한 줄 찍는데, MCP 클라이언트가 이를 파싱 오류로 기록한다. 동작에는 영향 없음.
logging.getLogger("mcp.client.stdio").setLevel(logging.CRITICAL)

# 이 서버는 실패해도 MCP 오류(is_error)가 아니라 일반 텍스트로 알려주므로 메시지 앞부분으로 실패를 판별한다
_FAILURE_PREFIXES = ("invalid", "failed", "error", "cannot", "could not", "unable")
_FAILURE_PHRASES = ("does not exist", "not writeable", "is not writable")


class WordWriter(Protocol):
    """그래프가 의존하는 문서 출력 인터페이스 (테스트에서는 가짜 구현으로 대체)."""

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        """Word MCP 도구를 호출하고 결과 메시지를 돌려준다."""
        ...


class WordMCP:
    """`async with WordMCP() as word:` 형태로 Word MCP 서버를 띄워 재사용한다."""

    def __init__(self) -> None:
        """Word MCP 서버를 stdio 하위 프로세스로 실행할 클라이언트를 준비한다."""
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        # stdio_client는 화이트리스트 환경변수만 넘기므로 PATH 등 전체 환경을 명시적으로 전달한다
        env = dict(os.environ) | {"FASTMCP_SHOW_CLI_BANNER": "false", "FASTMCP_LOG_LEVEL": "ERROR"}
        params = StdioServerParameters(command=WORD_MCP_COMMAND, args=WORD_MCP_ARGS, cwd=str(REPORTS_DIR), env=env)
        self._client = Client(params)

    async def __aenter__(self) -> WordMCP:
        """Word MCP 서버 프로세스를 띄우고 세션을 연결한다."""
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc) -> None:
        """세션을 닫고 서버 프로세스를 종료한다."""
        await self._client.__aexit__(*exc)

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        """도구를 호출하고 텍스트 결과를 돌려준다. 실패 메시지가 오면 예외로 올린다."""
        res = await self._client.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in res.content)
        lowered = text.strip().lower()
        if res.is_error or lowered.startswith(_FAILURE_PREFIXES) or any(p in lowered for p in _FAILURE_PHRASES):
            raise RuntimeError(f"Word MCP 도구 {tool} 실패: {text}")
        return text
