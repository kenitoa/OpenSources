import assert from 'node:assert/strict';
import test from 'node:test';
import { createExpressions } from '../web/expressions.js';

function element() {
  return {
    style: {}, children: [],
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children.length = 0; },
    setAttribute() {},
    addEventListener(type, handler) { this[type] = handler; },
  };
}

function panel() {
  const trace = [];
  const nodes = {
    '#groups': element(), '#motions': element(), '#selected': element(), '#strength': element(),
    canvas: { width: 500, height: 106, getContext: () => ({
      clearRect() { trace.length = 0; }, beginPath() {}, stroke() {},
      lineTo(x, y) { trace.push(Math.round(103 - y)); },
    }) },
  };
  const expressions = createExpressions({ querySelector: key => nodes[key] });
  return { expressions, rows: nodes['#motions'].children, strength: nodes['#strength'], trace };
}

test('brief eyelid and smile peaks stay visible without changing the live values or trace', () => {
  globalThis.document = { createElement: element };
  globalThis.ResizeObserver = class { observe() {} };
  const { expressions, rows, strength, trace } = panel();
  const scores = new Float32Array(52);
  expressions.update({ scores, time: 0 });
  scores[9] = .93;
  scores[10] = .12;
  scores[44] = .23;
  scores[45] = .79;
  scores[3] = .8;
  expressions.update({ scores, time: 33 });
  assert.equal(strength.textContent, '93%');
  assert.deepEqual(rows.map(row => row.children[2].textContent), ['93%', '12%', '0%', '23%', '79%', '0%']);
  scores.fill(0);
  scores[9] = .04;
  expressions.update({ scores, time: 66 });
  assert.equal(strength.textContent, '4%');
  assert.deepEqual(trace, [4, 93, 0]);
  assert.equal(rows[0].children[1].children[0].style.transform, 'scaleX(0.04)');
  const marker = index => rows[index].children[1].style.backgroundImage || '';
  assert.match(marker(0), /93%/);
  assert.match(marker(1), /12%/);
  assert.match(marker(3), /23%/);
  assert.match(marker(4), /79%/);
  assert.equal(marker(2), '');
  expressions.update({ scores, time: 300 });
  assert.equal(marker(0), '');
  scores[9] = .85;
  expressions.update({ scores, time: 333 });
  scores[9] = 0;
  expressions.update({ scores, time: 366 });
  assert.match(marker(0), /85%/);
  expressions.clear();
  assert.equal(marker(0), '');
  assert.equal(strength.textContent, '—');
  assert.deepEqual(trace, []);
});
