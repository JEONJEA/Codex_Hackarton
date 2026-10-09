"""실제 API·그래프를 사용하되 외부 LLM·DB·Word는 격리한다."""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

import agent.graph as graph_module
from agent.api import create_app
from agent.graph import build_graph
from agent.schemas import FaultResult, FollowupIntent, FollowupAnswer, VerdictResult
from tests.test_detailed_diagnosis import EVIDENCE, verdict


class MemoryHistory:
    def __init__(self):
        self.docs = {}

    async def reserve(self, tid):
        if tid in self.docs:
            return False
        now = datetime.now(UTC)
        self.docs[tid] = dict(_id=tid, title='새 상담', input=None, messages=[], status='new',
                              decision=None, created_at=now, updated_at=now)
        return True

    def append(self, doc, role, text, attachments=None):
        doc['messages'].append(dict(id=str(len(doc['messages'])), role=role, content=text,
                                    created_at=datetime.now(UTC), attachments=attachments or []))

    async def start(self, tid, data):
        doc = self.docs[tid]
        if doc['status'] != 'new':
            return False
        doc.update(input=data, title='LG 에어컨', status='processing')
        self.append(doc, 'user', data.get('symptom') or data.get('error_code') or '증상 미입력')
        return True

    async def get(self, tid):
        return deepcopy(self.docs.get(tid))

    async def begin_reply(self, tid, text, *, expected_status='question'):
        doc = self.docs[tid]
        if doc['status'] != expected_status:
            return False
        doc['status'] = 'processing'
        self.append(doc, 'user', text)
        return True

    async def finish(self, tid, *, content, status, decision, attachments):
        doc = self.docs[tid]
        doc.update(status=status, decision=decision)
        self.append(doc, 'assistant', content, attachments)
        return deepcopy(doc)

    async def mark_error(self, tid):
        self.docs[tid]['status'] = 'error'


class LLM:
    def __init__(self):
        self.calls = []
        self.bad_citation = False
        self.insufficient = False
        self.fail = False

    def with_structured_output(self, schema):
        owner = self
        class Runner:
            async def ainvoke(self, messages):
                if owner.fail:
                    raise RuntimeError('외부 모델 실패 주입')
                text = messages[-1].text
                owner.calls.append((schema, text))
                if schema is FollowupIntent:
                    latest = text.split('사용자:')[-1]
                    return FollowupIntent(intent='explain' if '뜻' in latest else 'diagnose')
                if schema is FollowupAnswer:
                    return FollowupAnswer(answer='연결된 기기의 냉난방 모드가 서로 다른 상황을 뜻합니다.',
                                          citations=[999] if owner.bad_citation else [1])
                if schema is FaultResult:
                    sufficient = not owner.insufficient and ('냉방' in text or '계속' in text or '스파크' in text)
                    return FaultResult(fault_name='모드 충돌', error_code=None, symptom=text,
                                       sufficient=sufficient, question=None if sufficient else '어떤 동작 중인가요?')
                assert schema is VerdictResult
                if '맞췄는데도 계속' in text:
                    return verdict(decision='AS_REQUIRED', summary='조치 후에도 반복되어 점검이 필요합니다.',
                                   steps=[], as_reason='모드 일치 조치 후 반복')
                return verdict()
        return Runner()


class Search:
    def __init__(self):
        self.queries = []
        self.hits = [EVIDENCE]
    async def search(self, query, *args, **kwargs):
        self.queries.append(query)
        return self.hits


@pytest.fixture
def setup(tmp_path, monkeypatch):
    history, llm, search = MemoryHistory(), LLM(), Search()
    reports = []
    async def write(state, word):
        reports.append(deepcopy(state))
        path = tmp_path / f'{len(reports)}.docx'
        path.write_bytes(b'test report')
        return str(path)
    monkeypatch.setattr(graph_module, 'write_report', write)
    @asynccontextmanager
    async def graph_context():
        yield build_graph(llm, search, object(), InMemorySaver())
    @asynccontextmanager
    async def history_context():
        yield history
    app = create_app(graph_context, history_context)
    with TestClient(app) as client:
        yield client, app, history, llm, search, reports


def diagnose(client, **changes):
    data = dict(brand='LG', category='에어컨', error_code='CH07')
    data.update(changes)
    response = client.post('/diagnose', json=data)
    assert response.status_code == 200
    return response.json()


def chat(client, tid, message):
    return client.post('/chat', json=dict(thread_id=tid, message=message))


def test_completed_diagnosis_accepts_multiple_turns_and_rejudges(setup):
    client, _, history, llm, search, reports = setup
    initial = diagnose(client)
    tid = initial['thread_id']
    assert initial['conversation']['can_reply']
    response = chat(client, tid, '모드를 맞췄는데도 계속 떠요.').json()
    assert response['thread_id'] == tid
    assert response['decision'] == 'AS_REQUIRED'
    assert response['conversation']['can_reply']
    assert len(search.queries) == 2 and '맞췄는데도 계속' in search.queries[-1]
    assert any(schema is FaultResult for schema, _ in llm.calls)
    assert reports[-1]['error_code'] == 'CH07'
    assert history.docs[tid]['input'] == dict(brand='LG', category='에어컨', error_code='CH07', symptom=None)
    again = chat(client, tid, '냉방 중 계속 떠요.')
    assert again.status_code == 200
    assert len(again.json()['conversation']['messages']) == 6
    assert client.get(f'/conversations/{tid}').json()['can_reply']


def test_explanation_reuses_evidence_and_keeps_old_attachment(setup):
    client, _, _, _, search, reports = setup
    initial = diagnose(client)
    response = chat(client, initial['thread_id'], '모드 충돌이 무슨 뜻이에요?').json()
    assert '서로 다른 상황' in response['message']
    assert response['attachments'] == []
    assert len(reports) == 1 and len(search.queries) == 1
    assert response['conversation']['messages'][1]['attachments']
    assert response['conversation']['can_reply']
    assert response['decision'] == initial['decision']


def test_invalid_explanation_citation_does_not_reach_user(setup):
    client, _, _, llm, _, _ = setup
    initial = diagnose(client)
    llm.bad_citation = True
    response = chat(client, initial['thread_id'], '무슨 뜻이에요?').json()
    assert '근거와 연결하지 못했습니다' in response['message']
    assert '서로 다른 상황' not in response['message']


def test_new_risk_overrides_explanation_intent(setup):
    client, _, _, _, search, _ = setup
    initial = diagnose(client)
    response = chat(client, initial['thread_id'], '스파크가 나는데 무슨 뜻이에요?').json()
    # 위험 조치가 모두 제외되면 판단을 보류하고 사용 중지를 안내한다.
    assert response['decision'] == 'UNDETERMINED'
    assert '사용을 중지' in response['message']
    assert len(search.queries) == 2


def test_question_resume_and_new_round_question_budget(setup):
    client, _, _, _, _, _ = setup
    initial = diagnose(client, error_code=None)
    assert initial['status'] == 'question'
    tid = initial['thread_id']
    completed = chat(client, tid, '냉방 중 문제가 생겨요.').json()
    assert completed['status'] == 'done'
    assert completed['conversation']['can_reply']
    assert any(m['content'] == '냉방 중 문제가 생겨요.' for m in completed['conversation']['messages'])


def test_missing_checkpoint_is_read_only_and_does_not_save_reply(setup):
    client, _, history, _, _, _ = setup
    initial = diagnose(client)
    tid = initial['thread_id']
    # 기록은 남았지만 이 프로세스에 체크포인트가 없는 상담을 재현한다.
    history.docs['old-session'] = deepcopy(history.docs[tid])
    history.docs['old-session']['_id'] = 'old-session'
    assert not client.get('/conversations/old-session').json()['can_reply']
    response = chat(client, 'old-session', '이어갈게요')
    assert response.status_code == 409
    assert len(history.docs['old-session']['messages']) == 2


def test_processing_or_busy_session_rejects_duplicate(setup):
    client, app, history, _, _, _ = setup
    tid = diagnose(client)['thread_id']
    app.state.in_flight.add(tid)
    assert chat(client, tid, '중복 요청').status_code == 409
    app.state.in_flight.clear()
    history.docs[tid]['status'] = 'processing'
    assert chat(client, tid, '중복 요청').status_code == 409
    assert len(history.docs[tid]['messages']) == 2


def test_followup_discards_old_evidence_when_new_search_is_empty(setup):
    client, _, _, _, search, _ = setup
    tid = diagnose(client)['thread_id']
    search.hits = []
    response = chat(client, tid, '냉방 중 다른 문제가 생겼어요.').json()
    assert response['decision'] == 'UNDETERMINED'
    assert '공식 문서를 찾지 못해' in response['message']


def test_each_followup_round_gets_its_own_clarification_budget(setup):
    client, _, _, llm, _, _ = setup
    tid = diagnose(client)['thread_id']
    llm.insufficient = True
    assert chat(client, tid, '또 이상해요.').json()['status'] == 'question'
    assert chat(client, tid, '잘 모르겠어요.').json()['status'] == 'question'
    assert chat(client, tid, '모르겠어요.').json()['status'] == 'done'
    assert chat(client, tid, '여전히 이상해요.').json()['status'] == 'question'


def test_failed_followup_preserves_user_input_and_reports_error(setup):
    client, _, history, llm, _, _ = setup
    tid = diagnose(client)['thread_id']
    llm.fail = True
    response = chat(client, tid, '냉방을 해도 계속 떠요.')
    assert response.status_code == 500
    assert response.json()['thread_id'] == tid
    assert history.docs[tid]['messages'][-1]['content'] == '냉방을 해도 계속 떠요.'
    doc = client.get(f'/conversations/{tid}').json()
    assert doc['status'] == 'error' and not doc['can_reply']
