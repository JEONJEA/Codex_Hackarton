# 가전제품 고장 진단 및 자가 조치·AS 안내 Agent

LangGraph + `gpt-6-luna` + 매뉴얼 RAG(Chroma) + Word 결과서 출력(Office-Word-MCP-Server).

## 워크플로

```
브랜드·제품 분류 선택 → 해당 조합의 에러코드 목록 표시 → 에러코드/증상 입력
                                     ↓
validate_input → identify_fault → retrieve → judge → safety_guard → respond
                       ↕
                  ask_user (최대 2회)
```

- 브랜드: **삼성 / LG / 모름**, 제품 분류: **세탁기 / 에어컨**.
- 에러코드와 증상은 각각 선택 입력. 둘 다 비어 있으면 추가 질문으로 확인합니다.
- 브랜드·제품 분류는 확정 입력입니다. AI 카테고리 분류·상품명 매칭 단계를 제거했습니다.
- 의미가 명확한 등록 코드는 설정 파일에서 직접 조회합니다. 증상만 있거나 코드가 모호하면 AI가 정리합니다.
- `F4`는 제품·설치 상황에 따라 의미가 다르므로 코드만 선택하면 발생 상황을 질문합니다.
- 정보가 부족한 상태로 질문 횟수를 초과하면 검색하지 않고 판단 불가로 마무리합니다.
<<<<<<< HEAD
- RAG는 선택한 브랜드·제품 분류의 모든 하위 폴더에 있는 임베딩 문서와 제조사 공통 문서를 검색합니다. 공식 출처가 확인된 자료 중 유사도 기준을 통과한 자료를 판단 근거로 사용합니다.
=======
- RAG는 선택한 브랜드·제품 분류에 해당하는 모든 임베딩 문서와 제조사 공통 문서를 검색합니다. `공통`, `에러코드`, `증상` 등 하위 폴더명으로 검색 범위를 제한하지 않습니다.
>>>>>>> infra/aws
- 판단은 공식 근거만 사용하고, 위험 증상은 사용자 원문에서 검사합니다. 최종 응답에 Word 결과서를 첨부합니다.
- 일반적인 AI 호출 횟수: 증상 해석 + 판단은 2회, 명확한 등록 코드는 판단 1회. 근거가 없으면 판단 모델을 호출하지 않습니다.
- 실제 LLM·RAG·Word 생성 시간은 서버 로그에 기록합니다. 실제 응답 시간은 모델·검색·문서 생성 환경에 따라 달라집니다.

## 실행

```bash
uv sync # 가상환경 만들고 이거 실행하면 내가 만든 라이브러리 버전 그대로 다운 받으니까 따라하세요 (전제서, 지용훈 필독!!!!!!!!!!)
cp .env.example .env          # OPENAI_API_KEY는 수동 입력

# 1) 매뉴얼 배치: docs/<브랜드>/<제품 분류>/<모델 또는 공통>/<파일>.pdf|.docx|.md
#    예) docs/LG/에어컨/공통/에러코드.md
#    제조사에 관계없이 적용 가능한 자료는 docs/공통/<제품 분류>/공통/ 에

# 2-a) Python API 서버 (Word MCP 서버는 자동으로 uvx로 실행됨)
uv run uvicorn agent.api:app --port 8000      # API: http://localhost:8000   문서: /docs

# 2-b) 프런트 화면을 Node로 별도 실행 (두 번째 터미널)
node web/server.mjs                          # 화면: http://localhost:3000

# 2-c) 터미널에서 바로 대화
uv run python -m agent.cli
```

Node 프런트는 `web/`의 정적 파일을 제공하고, `/options`, `/diagnose`, `/chat`, `/sessions`, `/conversations` 요청을 Python API로 전달합니다. 기본 API 주소는 `http://127.0.0.1:8000`이며, 다른 주소를 사용하려면 `API_BASE_URL` 환경 변수를 지정하세요.

웹 서버에는 실행 중인 MongoDB가 필요합니다. `.env`의 `MONGODB_URI`에 로컬 MongoDB 또는 Atlas 연결 문자열을,
`MONGODB_DATABASE`에 사용할 DB 이름을 지정하세요. 기본값은 `mongodb://localhost:27017/`, `appliance_agent`입니다.
이미 MongoDB가 있다면 해당 연결 주소를 사용하면 됩니다. Docker로 로컬 MongoDB를 실행하는 예시는 다음과 같습니다.

```bash
docker run -d --name appliance-mongo --restart unless-stopped -p 127.0.0.1:27017:27017 -v appliance-mongo-data:/data/db mongodb/mongodb-community-server:8.0-ubi8
```

MongoDB 연결에 실패하면 웹 서버 시작을 중단합니다. 상담 기록을 메모리에 대신 저장하지 않습니다.
CLI의 기존 실행에는 MongoDB가 필요하지 않습니다.

### MongoDB Docker 및 AWS 배포

인증과 전용 앱 계정이 있는 MongoDB Docker 이미지, 로컬 Compose,
서울 리전 EC2 + 암호화 EBS + ECR + GitHub Actions 배포 구성을 제공합니다.
이미지 빌드·인증·데이터 유지 검증 후 SSM으로 배포합니다. 기본은 DB 외부 포트를 닫고 SSM 터널로 접속하며, 외부 API 접속은 고정 IP 제한 설정을 따로 해야 합니다.
최초 인프라 생성과 GitHub Variables 설정은 [MongoDB AWS 배포 가이드](docs/deploy-mongodb-aws.md)를 따르세요.
Python API는 별도 컨테이너·ECR 저장소를 사용하며 `api-deploy.yml`로 같은 EC2에 배포합니다. 설정은 [Python API AWS 배포 가이드](docs/deploy-api-aws.md)를 따르세요.

### 매뉴얼 자동 색인

서버(또는 CLI)를 시작할 때마다 `docs/` 와 색인을 자동으로 맞춥니다. 따로 색인 명령을 실행할 필요가 없습니다.

| 상황                                | 동작                          |
| ----------------------------------- | ----------------------------- |
| 첫 실행 (`data/` 없음)              | `docs/` 의 모든 문서를 임베딩 |
| 이미 임베딩된 문서 (내용 해시 동일) | 건너뜀 — 임베딩 API 호출 없음 |
| 새로 넣은 문서 / 내용이 바뀐 문서   | 그 문서만 임베딩              |
| `docs/` 에서 지운 문서              | 색인에서도 삭제               |
| `EMBEDDING_MODEL` 또는 색인 메타데이터 버전 변경 | 전체 다시 임베딩 |

임베딩한 문서 목록은 `data/manifest.json` (파일별 SHA-256 해시), 벡터는 `data/chroma/` 에 저장됩니다.
서버를 끄지 않고 문서를 반영하거나 강제로 다시 만들 때:

```bash
uv run python -m rag.ingest            # 바뀐 문서만 (재시작 시 자동으로 하는 것과 같음)
uv run python -m rag.ingest --rebuild  # 전부 다시 임베딩
```

테스트 (OpenAI 키 불필요): `uv run pytest`

## 웹 입력 화면 (`web/index.html`)

`http://localhost:3000`에서 브랜드·제품 분류·에러코드를 선택하고 증상을 입력합니다 (Node 빌드·추가 패키지 설치 불필요). Node 프런트와 Python API를 각각 실행해야 합니다.

- 브랜드·제품 분류를 바꾸면 선택한 에러코드와 대기 중인 추가 질문을 초기화합니다.
- LG 에어컨 코드 목록은 **LG + 에어컨**에서만 표시합니다.
- 삼성·LG 세탁기 코드는 아직 등록하지 않았습니다. 해당 조합은 증상 입력으로 진행할 수 있습니다.
- 브랜드가 모름이면 에러코드 선택을 비활성화하고 제조사 공통 자료만 검색합니다.
- 에러코드가 목록에 없으면 미선택으로 두고 증상에 적어주세요.
- 결과 후 후속 질문·재진단, 결과서 다운로드, 접힌 연결 설정·요청 로그를 제공합니다.
- 상담 입력창은 계속 표시합니다. 전송 실패 시 초안을 보존하고, 서버가 이어가기 불가로 표시한 기록은 입력을 비활성화합니다.
- 왼쪽 **이전 상담** 목록에서 저장된 상담을 선택하면 최초 제품 입력부터 추가 질문·답변·최종 결과까지 표시합니다.
- **새 상담**을 누르면 제품 입력 폼으로 돌아갑니다. 상담 목록은 최근 수정 순이며 **더 보기**로 이전 기록을 불러옵니다.
- 선택한 상담 ID를 URL에 유지하므로 새로고침 후 같은 상담을 다시 엽니다.
- 로그인·인증·소유권 확인은 아직 적용하지 않았습니다. 현재 연결된 DB의 상담 목록을 함께 표시합니다.

코드와 설명은 `agent/catalog.json`에서 관리합니다. 첨부된 LG **에어컨** 코드표를 공식 안내와 대조해 등록했습니다.
지원 자료는 `docs/LG/에어컨/공통/에러코드.md`에 출처 URL과 확인일을 포함한 요약으로 저장했습니다.
이 요약의 출처: [LG 공식 에어컨 에러 안내](https://www.lge.co.kr/support/solutions-20154389991658).

**OpenAI 키 없이 화면 확인하기** — LLM·검색은 목 구현, Word 결과서는 실제 MCP 서버로 생성합니다.
목 서버의 결과는 연동 확인용이며 실제 진단 결과가 아닙니다.
목 서버도 상담 기록을 MongoDB에 저장하므로 동일한 MongoDB 연결 설정이 필요합니다.

```bash
uv run python scripts/mock_server.py      # http://localhost:8000
```

## 웹 API

### 옵션 조회

`GET /options`는 브랜드·제품 분류 목록을 제공합니다. 두 선택값을 모두 지정하면 해당 조합의 코드만 반환합니다.

```text
GET /options?brand=LG&category=에어컨     → LG 에어컨 코드 목록
GET /options?brand=삼성&category=세탁기   → 빈 코드 목록
```

### 새 진단

`POST /diagnose`로 새 상담을 시작합니다. `brand`와 `category`는 필수이고 `error_code`, `symptom`은 생략하거나 null로 보낼 수 있습니다.
빈 문자열도 미입력으로 처리합니다. 등록된 숫자 별칭(예: 07)은 공식 코드(CH07)로 변환합니다.
잘못된 브랜드·제품·에러코드 조합은 HTTP 422로 거부합니다.

```json
{
  "brand": "LG",
  "category": "에어컨",
  "error_code": "CH07",
  "symptom": null
}
```

응답 형태는 기존처럼 `{thread_id, status, message, decision, attachments}`입니다.
`status=question`이면 추가 답변이 필요하고, `done`이면 해당 턴의 응답이 완료된 상태입니다.
진단 턴에는 base64 Word 첨부가 있으며 설명 턴에는 첨부가 없습니다. `done`도 `conversation.can_reply=true`이면 대화를 이어갈 수 있습니다.
선택적으로 `POST /sessions`에서 ID를 먼저 발급하고 최초 진단에 `thread_id`를 지정할 수도 있습니다.
이미 사용한 ID로 새 진단을 요청하면 새로운 ID를 발급해 이전 제품 정보가 섞이지 않게 합니다.

### 추가 질문 답변과 후속 대화

`POST /chat`은 대기 중인 질문에 답하거나, 결과가 나온 상담에 후속 메시지를 보낼 때 사용합니다.
같은 `thread_id`에서 제품 정보와 대화를 유지합니다. 새 증상·조치 실패는 검색·판단·안전 검사를 다시 수행하고
새 결과서를 생성합니다. 기존 안내의 설명 요청은 저장된 공식 근거로 답하며 결과서를 다시 만들지 않습니다.
최초 진단은 `/diagnose` 폼 요청을 사용합니다.

```json
{
  "thread_id": "이전 응답의 상담 ID",
  "message": "설치 직후 냉방을 켰을 때 발생했어요"
}
```

질문 대기 또는 결과 안내 상태라도 서버에 이어갈 체크포인트가 없으면 HTTP 409를 반환합니다.
처리 중 중복 요청은 409, 빈 답변이나 브랜드 등 추가 필드를 보내면 HTTP 422를 반환합니다.
화면의 대화 기록은 MongoDB `conversations` 컬렉션에 상담 하나당 문서 하나로 저장됩니다.
LLM 실행 전에 사용자 입력을 저장하고, 실행 후 추가 질문 또는 최종 응답을 기록합니다.
응답에는 기존 필드와 함께 `conversation`(제품 정보·전체 메시지·`can_reply`)을 추가로 제공합니다.

그래프 실행 상태는 기존 `InMemorySaver`를 유지합니다. 서버 재시작 후에도 상담 기록은 조회할 수 있지만,
재시작 전 상담의 추가 질문과 결과 이후 대화는 이어갈 수 없습니다. 이 경우 화면은 기록과 비활성 입력창을 표시하며 새 상담을 안내합니다.
재시작 후에도 진행 중인 상담을 이어가는 MongoDB 체크포인터는 별도 후속 작업입니다.

### 이전 상담 조회

- `GET /conversations?offset=0&limit=30`: 최근 상담 목록과 `has_more`를 반환합니다. 메시지와 파일 내용은 목록에 포함하지 않습니다.
- `GET /conversations/{thread_id}`: 전체 대화, 최초 제품 입력, 진행 상태, 답변 가능 여부(`can_reply`)를 반환합니다.
- `GET /conversations/{thread_id}/attachments/{attachment_id}`: 해당 상담에 기록된 결과서를 다운로드합니다.

결과서 본문은 MongoDB에 넣지 않고 기존 `reports/` 파일 경로를 내부적으로 참조합니다.
이전 상담에서도 다운로드하려면 이 폴더를 보관해야 합니다. 파일이 없으면 API가 404를 반환합니다.
처리에 실패해도 먼저 저장한 사용자 입력은 남습니다. MongoDB 요청 실패는 HTTP 503으로 반환합니다.
추가 인덱스나 TTL은 설정하지 않습니다.

기록 API 검증: `uv run pytest tests/test_history.py`. 실제 MongoDB 검증은 기본적으로 로컬 27017 포트를 사용하며,
서버가 없으면 해당 검증만 건너뜁니다. 다른 테스트 서버를 쓰려면 `TEST_MONGODB_URI`를 지정하세요.
검증용 DB는 임의 이름으로 생성한 뒤 삭제합니다.

### 문서와 검색 범위

- 권장 경로: `docs/<LG|삼성|공통>/<세탁기|에어컨>/<모델명|공통>/<파일>`.
<<<<<<< HEAD
- 상담 검색은 `공통`, `에러코드`, `증상`, 모델명 등 하위 폴더명으로 제한하지 않습니다. 선택한 브랜드·제품 분류에 해당하는 공식 출처 확인 문서를 검색합니다.
=======
- 상담에서는 선택한 브랜드·제품 분류의 모든 임베딩 문서를 검색합니다. 세 번째 폴더명은 검색 제외 기준으로 사용하지 않습니다.
>>>>>>> infra/aws
- 제조사 `공통` 폴더에는 실제로 제조사에 관계없이 적용 가능한 자료만 넣습니다.
- 기존 `docs/<카테고리>/<상품명>/...` 경로도 읽습니다. 상품명에 LG·삼성이 명시되면 브랜드를 분류합니다.
  브랜드를 알 수 없는 기존 문서는 미분류로 저장하고 검색에서 제외합니다.
- 브랜드 메타데이터가 없는 이전 색인은 다음 동기화 때 다시 구성합니다.
- Markdown 자료는 `##` 섹션별로 청크를 나누고 `출처: https://...` URL을 근거와 결과서에 표시합니다.
- 삼성·LG 세탁기·제조사 공통 문서는 별도로 등록해야 해당 범위에서 실제 판단 근거를 얻을 수 있습니다.

## 결과서 출력: Office-Word-MCP-Server

직접 만든 서버가 아니라 공개된 [Office-Word-MCP-Server](https://github.com/GongRzhe/Office-Word-MCP-Server)
(`office-word-mcp-server==1.1.11`) 를 사용합니다. `uvx` 가 별도 격리 환경에서 실행하므로 따로 설치할 필요가 없습니다.

- 사용하는 도구: `create_document`, `add_heading`, `add_paragraph`, `add_table`, `format_table`
- 결과서 구성: 제품 정보(표) · 증상(표) · 판단 결과 · 조치 방법 · AS 안내 · 근거 문서 발췌
- .docx는 python-docx가 직접 만들기 때문에 MS Word 설치 여부·OS(Windows/macOS/Linux)와 무관하게 동작합니다.
- 이 서버는 실패를 MCP 오류가 아닌 일반 텍스트로 돌려주므로 `agent/word_mcp.py` 에서 메시지로 실패를 판별합니다.

## 구조

```
agent/   catalog.json(옵션·코드) catalog.py(조회) graph.py(워크플로) history.py(MongoDB 상담 기록) schemas.py prompts.py safety.py report.py(결과서 구성)
         retriever.py(RAG 호출) word_mcp.py(Word MCP 클라이언트) api.py(웹 서버) cli.py
rag/     store.py(Chroma+임베딩) documents.py(PDF/Word 파싱·청킹) ingest.py(색인 CLI)
web/     진단 입력·이전 상담 화면 (index.html, app.css, app.js)
scripts/ mock_server.py (프론트 개발용 목 서버)
docs/    매뉴얼 원본
```

설정은 `.env` / `agent/config.py` (모델명, 되묻기 횟수, 최소 유사도, 서비스센터 연락처, Word MCP 실행 명령).

# 보강

- Redis는 추가
- 서버 로그 추가 (print)
- checkpoint 도입 고민중

## 상세 응답과 Word 결과서

웹 응답과 Word 결과서는 같은 판단 데이터를 사용합니다. 결론에 이어 사용 여부와 우선 대응,
문제 설명과 판단 이유, 미확인 사항, 단계별 조치, AS 문의 경로와 전달할 정보를 제공합니다.
조치에는 공식 자료가 있는 경우에만 적용 조건·주의사항, 조치 후 확인 방법, 중단·AS 전환 기준을 표시합니다.
자가 조치 가능과 계속 사용 가능은 별도 판단이며, 사용 여부의 근거가 없으면 판단 불가로 안내합니다.
위험 증상이나 전문 작업이 감지되면 시스템 안전 규칙을 표시하고 사용 중지·전문 점검을 우선합니다.

- AI 출력 계약: `agent/schemas.py`, 판단 지침: `agent/prompts.py`.
- 근거·안전 처리: `agent/graph.py`.
- 웹 응답·결과서 내용 및 Word 서식: `agent/report.py`.
- Word 파일은 기존 MCP 도구로 만든 뒤 A4, 한국어 글꼴, 제목·문단 간격, 표와 하이퍼링크 서식을 적용합니다.
- 기본 글꼴은 macOS의 Apple SD Gothic Neo, Windows의 Malgun Gothic, Linux의 Noto Sans CJK KR입니다.
  다른 글꼴을 사용하려면 `.env`의 `REPORT_FONT`에 설치된 한글 글꼴 이름을 지정하세요.
- 결과서는 최초 입력과 추가 질문·답변·후속 대화를 보존하고, 판단·사용 여부·조치에서 인용한 자료만 발췌합니다.

### 상세 자료 검색과 출처

`docs/<브랜드>/<제품 분류>/증상/`과 `에러코드/`는 주제 폴더로 읽습니다.
이 폴더는 모델명으로 취급하지 않으며, 문서 제목과 적용 조건·주의사항을 검색 청크에 전달합니다.
검색 범위가 `공통`이어도 해당 조치가 모든 모델·유형에 적용된다는 뜻은 아닙니다.
한국어 경로의 NFC/NFD 차이는 메타데이터 분류에서 정규화합니다.

Markdown의 `출처: https://...` 또는 원문 대조 후 등록한 `rag/sources.json`에서 출처를 읽습니다.
진단 검색은 브랜드와 일치하는 공식 지원 문서 URL이 등록된 자료로 제한합니다.
현재 출처 목록에는 기존 본문과 대조한 새 제품 플라스틱 냄새, 스탠드형 CH53 자료를 연결했습니다.
원문 URL이 없는 상세 자료는 색인될 수 있지만 진단 근거로 사용하지 않습니다.
공식 URL 등록은 적용 조건·내용의 정확성까지 자동으로 검증한다는 뜻은 아닙니다.

색인 메타데이터 버전이 3으로 변경되어 **다음 실제 API/CLI 시작 시 기존 색인을 다시 구성하고 임베딩 API를 호출합니다.**
출처 목록 변경도 이후 증분 동기화에 반영합니다. 이번 코드 수정 과정에서는 기존 `data/` 색인을 갱신하지 않았습니다.

외부 API 호출 없는 집중 검증:

```bash
uv run pytest tests/test_detailed_diagnosis.py tests/test_document_search.py
node --test tests/test_message_render.mjs
```
