import os
from pathlib import Path

from dotenv import load_dotenv
from .catalog import CATEGORIES

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", ROOT / "reports"))
MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017/")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "appliance_agent")

# 진단 결과서 출력용 외부 Word MCP 서버 (Office-Word-MCP-Server)
WORD_MCP_COMMAND = os.getenv("WORD_MCP_COMMAND", "uvx")
WORD_MCP_ARGS = os.getenv("WORD_MCP_ARGS", "--from office-word-mcp-server==1.1.11 word_mcp_server").split()

LLM_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.4-mini")

# 사용자에게 같은 단계를 되묻는 최대 횟수. 초과하면 아는 정보로 진행한다.
MAX_ASKS_PER_STEP = int(os.getenv("MAX_ASKS_PER_STEP", "2"))
# 검색 결과를 근거로 인정하는 최소 코사인 유사도
MIN_EVIDENCE_SCORE = float(os.getenv("MIN_EVIDENCE_SCORE", "0.3"))
SEARCH_TOP_K = int(os.getenv("SEARCH_TOP_K", "6"))

DEFAULT_CATEGORIES = list(CATEGORIES)

SERVICE_CENTERS = {
    "LG": "LG전자 서비스센터 1544-7777 · https://www.lge.co.kr/support",
    "삼성": "삼성전자서비스 1588-3366 · https://www.samsungsvc.co.kr",
}
