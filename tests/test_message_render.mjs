import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { test } from 'node:test';

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.value = ''; this.classList = { add() {} }; }
  append(...children) { this.children.push(...children); }
  get lastChild() { return this.children.at(-1); }
  set textContent(value) { this.value = value; this.children = []; }
  get textContent() { return this.value + this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
}
const source = readFileSync(new URL('../web/app.js', import.meta.url), 'utf8');
const context = vm.createContext({ document: {
  createElement: tag => new Element(tag),
  createTextNode: text => { const node = new Element('#text'); node.textContent = text; return node; },
} });
vm.runInContext(source.slice(source.indexOf('function appendInline'), source.indexOf('function renderConversation')), context);
const descendants = node => [node, ...node.children.flatMap(child => typeof child === 'string' ? [] : descendants(child))];

test('상세 응답의 제목·목록·조치 조건·링크를 구조화한다', () => {
  const result = context.renderMessage('**조치 방법**\n1. 모드를 맞춰 주세요.\n   적용 조건: 조합 제품\n\n문의: https://www.lge.co.kr/support', 'assistant');
  const elements = descendants(result);
  assert.equal(elements.filter(e => e.tag === 'h3').length, 1);
  assert.equal(elements.filter(e => e.tag === 'li').length, 1);
  assert.equal(elements.find(e => e.tag === 'li').children[1].className, 'step-detail');
  const link = elements.find(e => e.tag === 'a');
  assert.equal(link.href, 'https://www.lge.co.kr/support');
  assert.equal(link.rel, 'noopener noreferrer');
});

test('사용자 HTML과 javascript 주소를 실행 가능한 요소로 만들지 않는다', () => {
  const text = '<img src=x onerror=alert(1)> javascript:alert(1) **내용**';
  const result = context.renderMessage(text, 'assistant');
  assert.equal(descendants(result).filter(e => e.tag === 'img' || e.tag === 'a').length, 0);
  assert.ok(result.textContent.includes('<img src=x onerror=alert(1)>'));
  const user = context.renderMessage(text, 'user');
  assert.equal(user.textContent, text);
  assert.equal(user.children.length, 0);
});

function appContext() {
  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) {
      const node = new Element('div');
      node.options = []; node.hidden = false;
      node.addEventListener = () => {}; node.setAttribute = () => {};
      node.replaceChildren = (...children) => { node.children = children; };
      node.focus = () => {}; node.scrollIntoView = () => {};
      nodes.set(id, node);
    }
    return nodes.get(id);
  };
  const ctx = vm.createContext({
    URL, URLSearchParams, Intl, Date, Map,
    location: { protocol: 'http:', origin: 'http://localhost', href: 'http://localhost/' },
    history: { replaceState() {} },
    document: {
      getElementById: get, querySelectorAll: () => [],
      createElement: tag => { const n = new Element(tag); n.setAttribute = () => {}; return n; },
      createTextNode: text => { const n = new Element('#text'); n.textContent = text; return n; },
    },
  });
  vm.runInContext(source.slice(0, source.lastIndexOf('initialize();')), ctx);
  vm.runInContext('loadHistory = async () => {};', ctx);
  return { ctx, get };
}

const conversation = (id, canReply = true) => ({ thread_id: id, title: 'LG 에어컨',
  created_at: '2026-10-09T00:00:00Z', status: 'done', input: {}, messages: [], can_reply: canReply });

test('결과 이후 입력창을 표시하고 서버의 답변 가능 상태를 따른다', () => {
  const { ctx, get } = appContext();
  ctx.renderConversation(conversation('one'));
  assert.equal(get('followup-form').hidden, false);
  assert.equal(get('followup').disabled, false);
  assert.equal(get('reply').disabled, false);
  ctx.renderConversation(conversation('one', false));
  assert.equal(get('followup-form').hidden, false);
  assert.equal(get('reply').disabled, true);
  assert.equal(get('readonly-note').hidden, false);
});

test('전송 실패·오류 기록 재조회에도 입력을 보존한다', async () => {
  const { ctx, get } = appContext();
  ctx.renderConversation(conversation('one'));
  get('followup').value = '조치해도 계속 떠요';
  ctx.failedDoc = conversation('one', false);
  vm.runInContext(`request = async (path) => {
    if (path === '/chat') { const error = new Error('실패'); error.threadId = 'one'; throw error; }
    return failedDoc;
  };`, ctx);
  await ctx.submit('/chat', { thread_id: 'one', message: '조치해도 계속 떠요' });
  assert.equal(get('followup').value, '조치해도 계속 떠요');
});

test('성공한 메시지만 입력을 비우고 상담별 초안을 보존한다', async () => {
  const { ctx, get } = appContext();
  ctx.renderConversation(conversation('one'));
  get('followup').value = '첫 상담 초안';
  ctx.renderConversation(conversation('two'));
  get('followup').value = '두 번째 상담 초안';
  ctx.renderConversation(conversation('one'));
  assert.equal(get('followup').value, '첫 상담 초안');
  ctx.responseDoc = conversation('one');
  vm.runInContext('request = async () => ({ conversation: responseDoc });', ctx);
  await ctx.submit('/chat', { thread_id: 'one', message: '첫 상담 초안' });
  assert.equal(get('followup').value, '');
  ctx.renderConversation(conversation('two'));
  assert.equal(get('followup').value, '두 번째 상담 초안');
});
