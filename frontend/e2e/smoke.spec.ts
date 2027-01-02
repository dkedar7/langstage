import { test, expect, type Page } from '@playwright/test';

test.describe('langstage', () => {
  test('streams an agent reply in the chat', async ({ page }) => {
    await page.goto('/');

    const input = page.getByPlaceholder('Send a message...');
    await expect(input).toBeVisible();

    await input.fill('hi');
    await input.press('Enter');

    // User message echoed, then the stub agent's streamed reply. (langstage
    // appends context like the working dir to the message, so match the stable
    // "stub reply:" prefix rather than the exact echoed text.)
    await expect(page.getByText('hi', { exact: true }).first()).toBeVisible();
    await expect(page.getByText(/stub reply:/)).toBeVisible({
      timeout: 30_000
    });
  });

  test('creates a schedule from the Schedules tab', async ({ page }) => {
    await page.goto('/');

    await page.getByRole('button', { name: 'Schedules' }).click();

    // Presets that name an hour are labeled UTC, matching the UTC cron
    // interpretation (gh #83).
    await expect(
      page.getByRole('button', { name: 'Weekdays 9am UTC' })
    ).toBeVisible();

    // Schedules persist in the test workspace across runs (gh #151), so use a
    // unique name to avoid colliding with jobs from other tests/retries.
    const name = `Nightly digest ${Date.now()}`;
    await page.getByPlaceholder(/^Name/).fill(name);
    await page.getByPlaceholder(/^Cron/).fill('0 9 * * 1-5');
    await page
      .getByPlaceholder('Prompt to run on schedule')
      .fill('Summarize the day');
    await page.getByRole('button', { name: 'Add' }).click();

    // The new job appears in the list with its name and cron expression.
    await expect(page.getByText(name)).toBeVisible();
    await expect(page.getByText('0 9 * * 1-5').first()).toBeVisible();
    // next_run is rendered in UTC (09:00 UTC), matching the entered cron. (gh #83)
    await expect(page.getByText(/09:00 UTC/).first()).toBeVisible();
  });

  test('rejects an invalid cron expression', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: 'Schedules' }).click();

    await page.getByPlaceholder(/^Name/).fill('Bad schedule');
    await page.getByPlaceholder(/^Cron/).fill('not-a-cron');
    await page
      .getByPlaceholder('Prompt to run on schedule')
      .fill('whatever');
    await page.getByRole('button', { name: 'Add' }).click();

    await expect(page.getByText(/Invalid cron expression/i)).toBeVisible();
  });

  test('attaches each extraction to its own tool call and shows its duration', async ({
    page
  }) => {
    // Replays the frame order langstage-core >= 1.0.36 puts on the SSE wire:
    // `extraction` comes AFTER its call's `tool_end` (the call is no longer
    // "running"), and `tool_end` carries a real `duration_ms` (gh #160). Two
    // parallel calls to the same tool finish in start order. The stub agent has no
    // tools, so the stream is canned; everything after the wire is the real UI.
    const frames = [
      { type: 'session_init', session_id: 'e2e-extraction' },
      { type: 'tool_start', id: 'call_a', name: 'think_tool', args: { reflection: 'first' }, node: 'tools' },
      { type: 'tool_start', id: 'call_b', name: 'think_tool', args: { reflection: 'second' }, node: 'tools' },
      { type: 'tool_end', id: 'call_a', name: 'think_tool', result: 'ok', status: 'success', error_message: null, duration_ms: 42 },
      { type: 'extraction', tool_name: 'think_tool', extracted_type: 'reflection', data: 'Reflection A' },
      { type: 'tool_end', id: 'call_b', name: 'think_tool', result: 'ok', status: 'success', error_message: null, duration_ms: 1500 },
      { type: 'extraction', tool_name: 'think_tool', extracted_type: 'reflection', data: 'Reflection B' },
      { type: 'complete', outcome: 'complete' }
    ];
    // A long `retry` keeps EventSource from reconnecting and replaying the frames.
    const body =
      'retry: 3600000\n\n' + frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join('');
    await page.route('**/api/stream*', (route) =>
      route.fulfill({ status: 200, contentType: 'text/event-stream', body })
    );

    await page.goto('/');

    const card = (arg: string, other: string) =>
      page.locator('div.rounded', { hasText: `(${arg})` }).filter({ hasNotText: `(${other})` });
    const first = card('first', 'second');
    const second = card('second', 'first');

    // Before the fix, A's extraction landed on the still-running call_b and B's was
    // dropped.
    await expect(first.getByText('Reflection A')).toBeVisible();
    await expect(first.getByText('42ms')).toBeVisible();
    await expect(first.getByText('Reflection B')).toHaveCount(0);
    await expect(second.getByText('Reflection B')).toBeVisible();
    await expect(second.getByText('1.5s')).toBeVisible();
    await expect(second.getByText('Reflection A')).toHaveCount(0);
  });

  // Canned SSE body: a long `retry` keeps EventSource from reconnecting and
  // replaying the frames.
  const sse = (frames: object[]) =>
    'retry: 3600000\n\n' + frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join('');

  test('answers an interrupt that allows respond', async ({ page }) => {
    // The interrupt the keyless demo agent raises on "ask me" (gh #195): an
    // `ask_user` request keyed `action`, not `tool`, with `respond` allowed.
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-respond' },
          {
            type: 'interrupt',
            action_requests: [{ action: 'ask_user', args: { question: 'What should I call you?' } }],
            review_configs: [],
            allowed_decisions: ['respond', 'approve']
          }
        ])
      })
    );
    const posted: unknown[] = [];
    await page.route('**/api/chat/interrupt', (route) => {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
    });

    await page.goto('/');

    // The label falls back to `action` instead of rendering blank.
    await expect(page.getByText('ask_user', { exact: true })).toBeVisible();
    await expect(page.getByText(/What should I call you\?/)).toBeVisible();
    // Approve is still offered alongside the answer box.
    await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reject' })).toHaveCount(0);

    const answer = page.getByRole('textbox', { name: 'Your response' });
    const respond = page.getByRole('button', { name: 'Respond' });
    await expect(respond).toBeDisabled();
    await answer.fill('   ');
    await expect(respond).toBeDisabled();

    await answer.fill('Call me Ada');
    await expect(respond).toBeEnabled();
    // Approve would drop the text, so it waits (gh #285).
    await expect(page.getByRole('button', { name: 'Approve' })).toBeDisabled();
    await expect(page.getByRole('status').filter({ hasText: 'Respond sends your text' })).toBeVisible();
    await answer.press('Enter');

    // One respond decision per action request, carrying the typed answer.
    await expect.poll(() => posted.length).toBe(1);
    expect(posted[0]).toEqual({
      session_id: 'e2e-respond',
      decisions: [{ type: 'respond', message: 'Call me Ada' }]
    });
    await expect(answer).toHaveCount(0);
  });

  test("shows all of a graph's own question, from its start", async ({ page }) => {
    // The README agent's `interrupt({"question": ..., "amount": ...})` names no action, and
    // was a blank box above Approve (gh #279). The long text checks the dialog isn't
    // scrolled down to the Respond box when it opens.
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-question' },
          {
            type: 'interrupt',
            action_requests: [
              { question: 'Send the refund?', amount: '40 EUR' },
              ...[1, 2, 3].map((n) => ({ name: `letter_${n}`, args: { text: 'line\n'.repeat(20) } }))
            ],
            review_configs: [],
            allowed_decisions: ['approve', 'reject', 'respond']
          }
        ])
      })
    );

    await page.goto('/');

    await expect(page.getByText('Send the refund?', { exact: true })).toBeInViewport();
    await expect(page.getByText('40 EUR', { exact: true })).toBeInViewport();
    await expect(page.getByRole('textbox', { name: 'Your response' })).toBeFocused();
  });

  test('shows the text of a bare-string interrupt', async ({ page }) => {
    // `interrupt("What is your name?")` reaches the wire as a string action request,
    // with core's default decisions. The question must show, not a blank card.
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-scalar' },
          {
            type: 'interrupt',
            action_requests: ['What is your name?'],
            review_configs: [],
            allowed_decisions: ['reject', 'edit', 'respond', 'approve']
          }
        ])
      })
    );

    await page.goto('/');

    await expect(page.getByText('What is your name?', { exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'The agent has a question' })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'Your response' })).toBeVisible();
  });

  // gh #285: `reason` is whether a reject can carry the text to the agent.
  for (const [name, request, configs, reason] of [
    ['a plain question', 'How many people are coming?', [], false],
    ['a payload with its own verbs', { question: 'Send it?', allowed_decisions: ['approve', 'reject', 'respond'] }, [], true],
    ['a middleware approval', { name: 'send', args: {} }, [{ action_name: 'send' }], true]
  ] as const) {
    test(`typed text is never dropped: ${name}`, async ({ page }) => {
      await page.route('**/api/stream*', (route) =>
        route.fulfill({
          status: 200,
          contentType: 'text/event-stream',
          body: sse([
            { type: 'session_init', session_id: 'e2e-typed' },
            {
              type: 'interrupt',
              action_requests: [request],
              review_configs: configs,
              allowed_decisions: ['approve', 'reject', 'respond']
            }
          ])
        })
      );
      const posted: { decisions: unknown }[] = [];
      await page.route('**/api/chat/interrupt', (route) => {
        posted.push(route.request().postDataJSON());
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
      });
      await page.goto('/');

      const answer = page.getByRole('textbox', { name: 'Your response' });
      const approve = page.getByRole('button', { name: 'Approve' });
      const reject = page.getByRole('button', { name: 'Reject' });
      await answer.fill('6');
      await expect(approve).toBeDisabled();
      if (reason) {
        await reject.click();
        await expect.poll(() => posted.length).toBe(1);
        expect(posted[0].decisions).toEqual([{ type: 'reject', message: '6' }]);
        return;
      }
      await expect(reject).toBeDisabled();
      await answer.fill('');
      await expect(reject).toBeEnabled();
      await approve.click();
      await expect.poll(() => posted.length).toBe(1);
      expect(posted[0].decisions).toEqual([{ type: 'approve' }]);
    });
  }

  test('an approval without respond still takes a reason', async ({ page }) => {
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-reason' },
          {
            type: 'interrupt',
            action_requests: [{ name: 'send', args: { to: 'ap@acme.example' } }],
            review_configs: [{ action_name: 'send', allowed_decisions: ['approve', 'reject'] }],
            allowed_decisions: ['approve', 'reject']
          }
        ])
      })
    );
    const posted: { decisions: unknown }[] = [];
    await page.route('**/api/chat/interrupt', (route) => {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
    });
    await page.goto('/');
    await expect(page.getByRole('button', { name: 'Respond' })).toHaveCount(0);
    await page.getByRole('textbox', { name: 'Reason for rejecting' }).fill('wrong address');
    await page.getByRole('button', { name: 'Reject' }).click();
    await expect.poll(() => posted.length).toBe(1);
    expect(posted[0].decisions).toEqual([{ type: 'reject', message: 'wrong address' }]);
  });

  test('shows no respond control when respond is not allowed', async ({ page }) => {
    // LangChain's HITL middleware keys the request `name` (the label's last fallback).
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-approve' },
          {
            type: 'interrupt',
            action_requests: [{ name: 'delete_file', args: { path: 'notes.txt' } }],
            review_configs: [],
            allowed_decisions: ['approve', 'reject']
          }
        ])
      })
    );
    const posted: unknown[] = [];
    await page.route('**/api/chat/interrupt', (route) => {
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
    });

    await page.goto('/');

    await expect(page.getByText('delete_file', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reject' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Respond' })).toHaveCount(0);
    await expect(page.getByRole('textbox', { name: 'Your response' })).toHaveCount(0);

    // Approve is unchanged.
    await page.getByRole('button', { name: 'Approve' }).click();
    await expect.poll(() => posted.length).toBe(1);
    expect(posted[0]).toEqual({ session_id: 'e2e-approve', decisions: [{ type: 'approve' }] });
  });

  test('renders reasoning as a collapsed Thinking block above the answer', async ({ page }) => {
    // The frames the demo agent streams on "think" (gh #196).
    await page.route('**/api/stream*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-reasoning' },
          { type: 'reasoning', content: 'Let me reason about this step by step. ', node: 'agent' },
          { type: 'reasoning', content: 'The answer is a reasoning frame demo.', node: 'agent' },
          { type: 'content', content: 'Done reasoning.', role: 'assistant', node: 'agent' },
          { type: 'complete', outcome: 'complete' }
        ])
      })
    );

    await page.goto('/');

    const thinking = page.getByRole('button', { name: 'Thinking' });
    const answer = page.getByText('Done reasoning.', { exact: true });
    await expect(thinking).toBeVisible();
    await expect(answer).toBeVisible();
    // Collapsed by default, and above the answer.
    await expect(thinking).toHaveAttribute('aria-expanded', 'false');
    await expect(page.getByText(/reason about this step by step/)).toHaveCount(0);
    const [t, a] = [await thinking.boundingBox(), await answer.boundingBox()];
    expect(t!.y).toBeLessThan(a!.y);

    // Expanding shows the chunks accumulated in order.
    await thinking.click();
    await expect(thinking).toHaveAttribute('aria-expanded', 'true');
    await expect(
      page.getByText(
        'Let me reason about this step by step. The answer is a reasoning frame demo.',
        { exact: true }
      )
    ).toBeVisible();
  });

  test('renders reasoning in the Board task detail', async ({ page }) => {
    const task = {
      task_id: 'e2e-task-reasoning',
      parent_id: null,
      title: 'Reasoning task',
      prompt: 'think about it',
      agent_spec: null,
      state: 'done',
      thread_id: 't1',
      created_at: '2026-10-11T00:00:00Z',
      started_at: '2026-10-11T00:00:01Z',
      finished_at: '2026-10-11T00:00:02Z',
      result: null,
      artifacts: null,
      error: null,
      interrupt: null
    };
    const json = (body: unknown) => ({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body)
    });
    await page.route(/\/api\/tasks(\?.*)?$/, (route) => route.fulfill(json([task])));
    await page.route(/\/api\/tasks\/e2e-task-reasoning$/, (route) => route.fulfill(json(task)));
    await page.route(/\/api\/tasks\/e2e-task-reasoning\/events$/, (route) =>
      route.fulfill(
        json([
          { type: 'reasoning', content: 'Task reasoning, ', node: 'agent' },
          { type: 'reasoning', content: 'in two chunks.', node: 'agent' },
          { type: 'content', content: 'Task answer.', role: 'assistant', node: 'agent' },
          { type: 'complete', outcome: 'complete' }
        ])
      )
    );

    await page.goto('/');
    await page.getByRole('button', { name: /^Board/ }).click();
    await page.getByText('Reasoning task').click();

    const thinking = page.getByRole('button', { name: 'Thinking' });
    await expect(thinking).toBeVisible();
    await expect(page.getByText('Task answer.', { exact: true })).toBeVisible();
    await thinking.click();
    await expect(page.getByText('Task reasoning, in two chunks.', { exact: true })).toBeVisible();
  });

  // A Board task paused on an interrupt, served with its transcript; returns the
  // decisions the page posts to /resume.
  async function openPausedTask(page: Page, interrupt: object) {
    const task = {
      task_id: 'e2e-task-review',
      parent_id: null,
      title: 'Paused task',
      prompt: 'deploy it',
      agent_spec: null,
      state: 'review_needed',
      thread_id: 't2',
      created_at: '2026-10-11T00:00:00Z',
      started_at: '2026-10-11T00:00:01Z',
      finished_at: null,
      result: null,
      artifacts: null,
      error: null,
      interrupt
    };
    const json = (body: unknown) => ({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body)
    });
    await page.route(/\/api\/tasks(\?.*)?$/, (route) => route.fulfill(json([task])));
    await page.route(/\/api\/tasks\/e2e-task-review$/, (route) => route.fulfill(json(task)));
    await page.route(/\/api\/tasks\/e2e-task-review\/events$/, (route) =>
      route.fulfill(json([{ type: 'content', content: 'Checking the target.', role: 'assistant', node: 'agent' }]))
    );
    const posted: unknown[] = [];
    await page.route(/\/api\/tasks\/e2e-task-review\/resume$/, (route) => {
      posted.push(route.request().postDataJSON());
      return route.fulfill(json({ ok: true }));
    });

    await page.goto('/');
    await page.getByRole('button', { name: /^Board/ }).click();
    await page.getByText('Paused task').click();
    return posted;
  }

  test('a resumed tool call keeps one card in the chat', async ({ page }) => {
    // After an approval the resumed turn re-announces the call it paused in, with
    // the same id. The UI used to add a second card and leave the first spinning.
    const args = { order_id: 'NW-1041', amount: 189 };
    // Frames on the first connection only: the page reconnects when the stream
    // ends, and a real server never repeats frames (gh #236). A repeat would be a
    // new call now that cards are matched per turn (gh #239).
    let served = false;
    await page.route('**/api/stream*', (route) => {
      const first = !served;
      served = true;
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sse([
          { type: 'session_init', session_id: 'e2e-resumed-call' },
          ...(first
            ? [
                { type: 'tool_start', id: 'call_r', name: 'issue_refund', args, node: 'tools' },
                { type: 'tool_start', id: 'call_r', name: 'issue_refund', args, node: 'tools' },
                { type: 'tool_end', id: 'call_r', name: 'issue_refund', result: 'Refund RF-2001 issued', status: 'success', error_message: null, duration_ms: 88 },
                { type: 'content', content: 'Refund issued.', role: 'assistant', node: 'agent' },
                { type: 'complete', outcome: 'complete' }
              ]
            : [])
        ])
      });
    });
    await page.goto('/');

    await expect(page.getByText('Refund issued.', { exact: true })).toBeVisible();
    await expect(page.getByText('issue_refund', { exact: true })).toHaveCount(1);
    await expect(page.getByText('88ms')).toBeVisible();
  });

  test('a resumed Board task keeps one card for the call it paused in', async ({ page }) => {
    const task = {
      task_id: 'e2e-task-resumed',
      parent_id: null,
      title: 'Resumed task',
      prompt: 'refund it',
      agent_spec: null,
      state: 'done',
      thread_id: 't3',
      created_at: '2026-10-11T00:00:00Z',
      started_at: '2026-10-11T00:00:01Z',
      finished_at: '2026-10-11T00:00:09Z',
      result: 'Refund issued.',
      artifacts: null,
      error: null,
      interrupt: null
    };
    const json = (body: unknown) => ({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body)
    });
    const args = { order_id: 'NW-1041', amount: 189 };
    await page.route(/\/api\/tasks(\?.*)?$/, (route) => route.fulfill(json([task])));
    await page.route(/\/api\/tasks\/e2e-task-resumed$/, (route) => route.fulfill(json(task)));
    await page.route(/\/api\/tasks\/e2e-task-resumed\/events$/, (route) =>
      route.fulfill(
        json([
          // The first run pauses inside the tool; the resumed run re-announces it.
          { type: 'tool_start', id: 'call_r', name: 'issue_refund', args, node: 'tools' },
          { type: 'interrupt', action_requests: [{ name: 'issue_refund', args }], allowed_decisions: ['approve'] },
          { type: 'complete', outcome: 'interrupted' },
          { type: 'tool_start', id: 'call_r', name: 'issue_refund', args, node: 'tools' },
          { type: 'tool_end', id: 'call_r', name: 'issue_refund', result: 'Refund RF-2001 issued', status: 'success', error_message: null, duration_ms: 88 },
          { type: 'content', content: 'Refund issued.', role: 'assistant', node: 'agent' },
          { type: 'complete', outcome: 'complete' }
        ])
      )
    );

    await page.goto('/');
    await page.getByRole('button', { name: /^Board/ }).click();
    await page.getByText('Resumed task').click();

    const modal = page.locator('div.fixed.inset-0');
    await expect(modal.getByText('Refund issued.', { exact: true })).toBeVisible();
    await expect(modal.getByText('issue_refund', { exact: true })).toHaveCount(1);
    await expect(modal.getByText('88ms')).toBeVisible();
  });

  test('a Board task shows follow-ups and review answers as user turns', async ({ page }) => {
    // core #233: the task log now records the human side; the modal shows it in order.
    const task = {
      task_id: 'e2e-task-turns',
      parent_id: null,
      title: 'Turns task',
      prompt: 'please ask me my name',
      agent_spec: null,
      state: 'done',
      thread_id: 't4',
      created_at: '2026-11-08T00:00:00Z',
      started_at: '2026-11-08T00:00:01Z',
      finished_at: '2026-11-08T00:00:09Z',
      result: 'Done.',
      artifacts: null,
      error: null,
      interrupt: null
    };
    const json = (body: unknown) => ({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body)
    });
    await page.route(/\/api\/tasks(\?.*)?$/, (route) => route.fulfill(json([task])));
    await page.route(/\/api\/tasks\/e2e-task-turns$/, (route) => route.fulfill(json(task)));
    await page.route(/\/api\/tasks\/e2e-task-turns\/events$/, (route) =>
      route.fulfill(
        json([
          { type: 'interrupt', action_requests: [{ action: 'ask_user', args: { question: 'Name?' } }], allowed_decisions: ['respond'] },
          { type: 'complete', outcome: 'interrupted' },
          { type: 'resume', decisions: [{ type: 'respond', message: 'Acme Bot' }] },
          { type: 'content', content: 'Hello, Acme Bot.', role: 'assistant', node: 'agent' },
          { type: 'complete', outcome: 'complete' },
          { type: 'user', role: 'user', content: 'second question' },
          { type: 'content', content: 'Answer two.', role: 'assistant', node: 'agent' },
          { type: 'complete', outcome: 'complete' },
          { type: 'resume', decisions: [{ type: 'reject', message: 'not now' }] },
          { type: 'resume', decisions: [{ type: 'approve' }] },
          { type: 'resume', decisions: [] }
        ])
      )
    );

    await page.goto('/');
    await page.getByRole('button', { name: /^Board/ }).click();
    await page.getByText('Turns task').click();

    const modal = page.locator('div.fixed.inset-0');
    const order = ['please ask me my name', 'Acme Bot', 'Hello, Acme Bot.', 'second question',
      'Answer two.', 'Rejected: not now', 'Approved', 'Answered the review'];
    for (const t of order) await expect(modal.getByText(t, { exact: true })).toBeVisible();
    const text = (await modal.innerText()).replace(/\s+/g, ' ');
    let at = -1;
    for (const t of order) {
      const i = text.indexOf(t, at + 1);
      expect(i, `${t} after position ${at}`).toBeGreaterThan(at);
      at = i;
    }
  });

  test('answers a paused Board task that allows respond', async ({ page }) => {
    // gh #198: the review gate offered only Approve/Reject and never showed the
    // question, so a background task that asked one couldn't be answered.
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{ action: 'ask_user', args: { question: 'Which region should I deploy to?' } }],
      review_configs: [],
      allowed_decisions: ['respond', 'approve']
    });

    await expect(page.getByText('ask_user', { exact: true })).toBeVisible();
    await expect(page.getByText(/Which region should I deploy to\?/)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reject' })).toHaveCount(0);

    const respond = page.getByRole('button', { name: 'Respond' });
    await expect(respond).toBeDisabled();
    await page.getByRole('textbox', { name: 'Your response' }).fill('us-west-2');
    await respond.click();
    await expect.poll(() => posted).toEqual([
      { decisions: [{ type: 'respond', message: 'us-west-2' }] }
    ]);
  });

  test('a paused Board task offers Edit when the interrupt allows it', async ({ page }) => {
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{ tool: 'deploy', args: { region: 'us-east-1' }, description: 'Deploy the app' }],
      review_configs: [],
      allowed_decisions: ['approve', 'edit', 'reject']
    });

    await expect(page.getByText('deploy', { exact: true })).toBeVisible();
    await expect(page.getByText('Deploy the app')).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'Your response' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Edit' }).click();
    await page.getByRole('textbox', { name: 'region' }).fill('eu-west-1');
    await page.getByRole('button', { name: 'Approve with edits' }).click();
    await expect.poll(() => posted).toEqual([
      { decisions: [{ type: 'edit', edited_action: { name: 'deploy', args: { region: 'eu-west-1' } } }] }
    ]);
  });

  test('Approve sends an open edit, never the original action (gh #267)', async ({ page }) => {
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [
        { name: 'send_email', args: { to: 'all@example.com' } },
        { name: 'send_email', args: { to: 'boss@example.com' } }
      ],
      review_configs: [],
      allowed_decisions: ['approve', 'edit', 'reject']
    });

    // Each action has its own Edit; edit only the second one.
    const edits = page.getByRole('button', { name: /^Edit send_email/ });
    await expect(edits).toHaveCount(2);
    await edits.nth(1).click();
    await expect(page.getByRole('textbox', { name: 'to', exact: true })).toHaveValue('boss@example.com');
    await page.getByRole('button', { name: 'Edit as JSON' }).click();
    const box = page.getByRole('textbox', { name: 'Arguments of send_email as JSON' });
    await expect(box).toHaveValue(/boss@example\.com/);

    // Invalid JSON is reported and nothing is sent.
    await box.fill('{"to": "me@example.com",}');
    await page.getByRole('button', { name: 'Approve with edits' }).click();
    await expect(page.getByRole('alert')).toContainText('Not valid JSON');
    expect(posted).toEqual([]);

    await box.fill('{"to": "me@example.com"}');
    await page.getByRole('button', { name: 'Approve with edits' }).click();
    await expect.poll(() => posted).toEqual([
      {
        decisions: [
          { type: 'approve' },
          { type: 'edit', edited_action: { name: 'send_email', args: { to: 'me@example.com' } } }
        ]
      }
    ]);
  });

  test('a discarded edit goes back to a plain Approve (gh #267)', async ({ page }) => {
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{ name: 'deploy', args: { region: 'us-east-1' } }],
      review_configs: [],
      allowed_decisions: ['approve', 'edit', 'reject']
    });
    await page.getByRole('button', { name: 'Edit deploy' }).click();
    await page.getByRole('textbox', { name: 'region' }).fill('eu-west-1');
    await page.getByRole('button', { name: 'Discard edit' }).click();
    await expect(page.getByRole('textbox', { name: 'region' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect.poll(() => posted).toEqual([{ decisions: [{ type: 'approve' }] }]);
  });

  test('a script is read and edited as text, not escaped JSON (gh #269)', async ({ page }) => {
    const script = '#!/usr/bin/env bash\nset -euo pipefail\n\n# drop old archives\n' +
      "find archive -name '*.gz' -mtime +90 -print -delete\necho \"done\"\n";
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{
        name: 'write_file',
        args: { path: 'rotate.sh', content: script, mode: 493, note: 'x\u202ey' },
        description: "Tool execution requires approval\n\nTool: write_file\nArgs: {'path': 'rotate.sh'}"
      }],
      review_configs: [],
      allowed_decisions: ['approve', 'edit', 'reject']
    });

    // Read: real lines and quotes, the number says it is one, the hidden character shows.
    const modal = page.locator('div.fixed.inset-0');
    await expect(modal.getByLabel('content')).toHaveText(script, { useInnerText: true });
    await expect(modal).not.toContainText('\\n');
    await expect(modal.getByText('mode number')).toBeVisible();
    await expect(modal.getByLabel('note')).toContainText('U+202E');
    await expect(modal.getByText('Tool execution requires approval', { exact: true })).toBeVisible();

    // Edit: Enter adds a line.
    await page.getByRole('button', { name: 'Edit write_file' }).click();
    const box = page.getByRole('textbox', { name: 'content' });
    await expect(box).toHaveValue(script);
    await box.press('Control+End');
    await box.pressSequentially('exit 0');
    await box.press('Enter');

    // A number that isn't one is reported on its own box, and nothing is sent.
    const mode = page.getByRole('textbox', { name: 'mode' });
    await mode.fill('rwx');
    await page.getByRole('button', { name: 'Approve with edits' }).click();
    await expect(page.getByRole('alert')).toContainText('Not valid JSON');
    await expect(mode).toHaveAttribute('aria-invalid', 'true');
    expect(posted).toEqual([]);
    await mode.fill('420');

    // As JSON and back: the edit is kept, and an argument can be added.
    await page.getByRole('button', { name: 'Edit as JSON' }).click();
    const all = page.getByRole('textbox', { name: 'Arguments of write_file as JSON' });
    const args = { path: 'rotate.sh', content: `${script}exit 0\n`, mode: 420, note: 'x\u202ey' };
    expect(JSON.parse(await all.inputValue())).toEqual(args);
    await all.fill(JSON.stringify({ ...args, owner: 'ops' }));
    await page.getByRole('button', { name: 'Edit as fields' }).click();
    await expect(page.getByRole('textbox', { name: 'owner' })).toHaveValue('ops');

    await page.getByRole('button', { name: 'Approve with edits' }).click();
    await expect.poll(() => posted).toEqual([
      { decisions: [{ type: 'edit', edited_action: { name: 'write_file', args: { ...args, owner: 'ops' } } }] }
    ]);
  });

  test('a long argument says how much there is, and opens in full (gh #269)', async ({ page }) => {
    const lines = Array.from({ length: 60 }, (_, i) => `line ${i + 1}`).join('\n');
    await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{ name: 'write_file', args: { content: lines } }],
      review_configs: [],
      allowed_decisions: ['approve']
    });
    const value = page.getByLabel('content', { exact: true });
    const clipped = () => value.evaluate((el) => el.scrollHeight > el.clientHeight + 1);
    expect(await clipped()).toBe(true);
    await page.getByRole('button', { name: 'Scroll to read it all, or show all 60 lines' }).click();
    expect(await clipped()).toBe(false);
    await page.getByRole('button', { name: 'Show less' }).click();
    expect(await clipped()).toBe(true);
  });

  test('a paused Board task with no allowed verbs keeps Approve and Reject', async ({ page }) => {
    const posted = await openPausedTask(page, {
      type: 'interrupt',
      action_requests: [{ tool: 'deploy', args: {} }]
    });

    await expect(page.getByRole('button', { name: 'Reject' })).toBeVisible();
    await page.getByRole('button', { name: 'Approve' }).click();
    await expect.poll(() => posted).toEqual([{ decisions: [{ type: 'approve' }] }]);
  });
});
