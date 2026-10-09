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
