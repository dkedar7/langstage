import { test, expect } from '@playwright/test';
import {
  editedArgs,
  hiddenCharacters,
  jsonEdit,
  kindOf,
  requestText,
  shownDescription,
  startEdit,
  visiblePieces,
  type ArgsEdit
} from '../src/approvalArgs';

/** gh #269: approval arguments are read and edited as text, not escaped JSON. No browser. */

const shown = (text: string) =>
  visiblePieces(text)
    .map((p) => ('text' in p ? p.text : `[${p.mark}]`))
    .join('');

test.describe('characters a reader cannot see', () => {
  test('ordinary text, line breaks and emoji are left alone', () => {
    for (const text of ['one two\nthree', 'naïve café — 日本語', '👩‍💻 ok 👨‍👩‍👧 👍🏽', '']) {
      expect(shown(text)).toBe(text);
    }
  });

  test('tabs, carriage returns and spaces at the end of a line are marked', () => {
    expect(shown('a\tb')).toBe('a[⇥]b');
    expect(shown('a\r\nb')).toBe('a[␍]\nb');
    expect(shown('a  \nb ')).toBe('a[··]\nb[·]');
    expect(shown('a  b')).toBe('a  b');
    expect(hiddenCharacters('a\tb \r\n')).toEqual([]);
  });

  test('direction overrides, zero-width and blank characters are named', () => {
    expect(shown('a‮b')).toBe('a[U+202E]b');
    expect(shown('rm​ -rf /')).toBe('rm[U+200B] -rf[U+00A0]/');
    expect(shown('\u001b[31m')).toBe('[U+001B][31m');
    expect(shown('a‍b')).toBe('a[U+200D]b');
    expect(shown('xㅤy')).toBe('x[U+3164]y');
    expect(hiddenCharacters('‮a‮b​')).toEqual(['U+202E', 'U+200B']);
  });
});

test.describe('editing', () => {
  const type = (edit: ArgsEdit, key: string, text: string): ArgsEdit =>
    edit.mode === 'fields' ? { ...edit, text: { ...edit.text, [key]: text } } : edit;

  test('text goes back exactly as typed; other values stay what they were', () => {
    const args = { path: 'a.sh', content: 'echo "hi"\n', n: 5, code: '5', opts: { dry: true }, none: null };
    const edit = startEdit(args);
    expect(editedArgs(edit)).toEqual({ ok: true, args });
    expect(editedArgs(type(edit, 'content', 'line 1\n"two"\n\ttab'))).toEqual({
      ok: true,
      args: { ...args, content: 'line 1\n"two"\n\ttab' }
    });
    // A text argument is always text, whatever it looks like.
    expect(editedArgs(type(edit, 'code', '{"a": 1}'))).toMatchObject({ args: { code: '{"a": 1}' } });
    expect(editedArgs(type(edit, 'n', '7'))).toMatchObject({ args: { n: 7 } });
  });

  test('a value that does not parse names its argument', () => {
    const result = editedArgs(type(startEdit({ to: 'a', n: 5 }), 'n', 'seven'));
    expect(result).toMatchObject({ ok: false, key: 'n' });
    expect(!result.ok && result.error).toContain('Not valid JSON');
  });

  test('Windows line endings survive a text box', () => {
    const edit = startEdit({ text: 'a\r\nb\r\n' });
    // What a browser hands back after a change: every ending is a plain \n.
    expect(editedArgs(type(edit, 'text', 'a\nB\nc\n'))).toEqual({ ok: true, args: { text: 'a\r\nB\r\nc\r\n' } });
    const mixed = startEdit({ text: 'a\r\nb\n' });
    expect(editedArgs(mixed)).toEqual({ ok: true, args: { text: 'a\r\nb\n' } });
  });

  test('as JSON: arguments can be added, and must be an object', () => {
    expect(startEdit({}).mode).toBe('json');
    expect(startEdit(undefined)).toEqual({ mode: 'json', text: '{}' });
    expect(editedArgs({ mode: 'json', text: '{"a": 1, "__proto__": 2}' }).ok).toBe(true);
    for (const text of ['[1]', 'null', '"x"']) {
      expect(editedArgs({ mode: 'json', text })).toMatchObject({ ok: false, key: null });
    }
    expect(editedArgs({ mode: 'json', text: '{"a": 1,}' })).toMatchObject({ ok: false, key: null });
    expect(editedArgs(jsonEdit({ a: 'x\ny' }))).toEqual({ ok: true, args: { a: 'x\ny' } });
  });
});

test('only a value that is not text says what it is', () => {
  expect([5, true, null, [1], { a: 1 }, '5'].map(kindOf)).toEqual([
    'number', 'boolean', 'null', 'list', 'object', null
  ]);
});

test("LangChain's default description loses its raw copy of the arguments", () => {
  const raw = "Tool execution requires approval\n\nTool: write_file\nArgs: {'content': '#!/bin/sh\\necho {}'}";
  expect(shownDescription(raw, 'write_file')).toBe('Tool execution requires approval');
  expect(shownDescription(raw, 'other')).toBe(raw);
  expect(shownDescription('Write it', 'write_file')).toBe('Write it');
  expect(shownDescription(undefined, 'write_file')).toBe('');
});

test.describe("what a request says besides its arguments (gh #279)", () => {
  test("a graph's own question and its values", () => {
    expect(requestText({ question: 'Refund?', amount: 129.5 }, '')).toEqual({
      text: 'Refund?',
      details: { amount: 129.5 }
    });
    expect(requestText({ total: 3 }, '')).toEqual({ text: '', details: { total: 3 } });
    expect(requestText({ description: 'Send it?', question: 'Sure?' }, '')).toEqual({
      text: 'Send it?',
      details: { question: 'Sure?' }
    });
  });

  test('a named action shows its other values, and only those', () => {
    const args = { to: 'a' };
    expect(requestText({ name: 'send', args, description: 'Send it' }, 'send')).toEqual({ text: 'Send it' });
    expect(requestText({ action: 'refund', order: 'A-17' }, 'refund')).toEqual({
      text: '',
      details: { order: 'A-17' }
    });
  });

  test('only the key used as the heading is left out (gh #283)', () => {
    expect(requestText({ action: 'delete_customer', name: 'Acme Corp' }, 'delete_customer').details).toEqual({
      name: 'Acme Corp'
    });
    expect(requestText({ question: 'Delete this record?', id: 4711 }, '').details).toEqual({ id: 4711 });
    expect(requestText({ question: 'Open a ticket?', type: 'P1 outage' }, '').details).toEqual({
      type: 'P1 outage'
    });
    expect(requestText({ name: 'ask_user', action: 'ask_user' }, 'ask_user')).toEqual({ text: '' });
    // A LangChain tool call's own bookkeeping isn't the graph's.
    expect(requestText({ name: 'send', args: {}, id: 'call_1', type: 'tool_call' }, 'send')).toEqual({ text: '' });
  });
});
