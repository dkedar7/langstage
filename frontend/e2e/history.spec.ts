import { test, expect, type Page } from '@playwright/test';
import { spawn, execFileSync, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

/**
 * History (gh #232): past conversations are listed from the server's checkpointer,
 * reopened, continued and deleted.
 *
 * These tests run their own server (own port, own temp workspace) so they can
 * restart it and so no other spec's conversations show up in the list. The agent
 * (history_agent.py) has no checkpointer of its own, so the server attaches the
 * durable SQLite one, like a normal `langstage run`.
 */
const here = path.dirname(fileURLToPath(import.meta.url));
const agent = `${path.resolve(here, 'history_agent.py')}:graph`;
const PORT = 4191;
const BASE = `http://localhost:${PORT}`;

let server: ChildProcess | null = null;
let workspace = '';

/** GET a path on the test server; resolves to the status, or null when nothing answers. */
function probe(pathname: string): Promise<number | null> {
  // node:http rather than fetch: polling a closed port with fetch can abort the
  // Playwright worker on Windows (a libuv assertion in Node).
  return new Promise((resolve) => {
    const req = http.get(`${BASE}${pathname}`, (res) => {
      res.resume();
      resolve(res.statusCode ?? null);
    });
    req.on('error', () => resolve(null));
    req.setTimeout(2000, () => {
      req.destroy();
      resolve(null);
    });
  });
}

const listening = async () => (await probe('/api/health')) !== null;

async function startServer(): Promise<void> {
  // A server left over from an interrupted run would answer for ours, with its own
  // workspace: refuse to mistake it for the one started here.
  if (await listening()) {
    throw new Error(`port ${PORT} is already in use; stop the process listening on it and rerun`);
  }
  const args = ['run', '--agent', agent, '--port', String(PORT), '--no-browser', '--workspace', workspace];
  // On Windows the console script is langstage.exe (a launcher that runs Python as
  // its child, which is why stopServer ends the whole process tree).
  server = spawn(process.platform === 'win32' ? 'langstage.exe' : 'langstage', args, {
    stdio: 'ignore',
    windowsHide: true
  });
  server.on('error', () => {
    // Reported by the readiness wait below, which then times out.
  });
  const deadline = Date.now() + 90_000;
  while (Date.now() < deadline) {
    if ((await probe('/api/config')) === 200) return;
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('the History test server did not start');
}

async function stopServer(): Promise<void> {
  const proc = server;
  server = null;
  if (!proc || proc.exitCode !== null) return;
  const exited = new Promise((r) => proc.once('exit', r));
  if (process.platform === 'win32') {
    // The console-script launcher runs Python as a child: stop the whole tree.
    try {
      execFileSync('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { stdio: 'ignore' });
    } catch {
      // already gone
    }
  } else {
    proc.kill('SIGTERM');
  }
  await Promise.race([exited, new Promise((r) => setTimeout(r, 15_000))]);
  // Wait until the port is released, so a restart can bind it.
  const deadline = Date.now() + 15_000;
  while (Date.now() < deadline && (await listening())) {
    await new Promise((r) => setTimeout(r, 200));
  }
}

async function send(page: Page, text: string) {
  const input = page.getByPlaceholder('Send a message...');
  await expect(page.getByText('Connected', { exact: true })).toBeVisible();
  await input.fill(text);
  await input.press('Enter');
}

const historyButton = (page: Page) => page.getByRole('button', { name: 'History', exact: true });
const readOnlyNotice = (page: Page) => page.getByRole('status').filter({ hasText: 'Read-only.' });
const continueHere = (page: Page) => page.getByRole('button', { name: 'Continue here' });

/** Wait until the page has saved its conversation (it does so shortly after a turn). */
async function saved(page: Page, messages: number) {
  await page.waitForFunction((n) => {
    const state = JSON.parse(localStorage.getItem('langstage-session') ?? '{}');
    return (state.messages ?? []).length >= n;
  }, messages);
}
const historyList = (page: Page) => page.getByRole('dialog', { name: 'Past conversations' });
const row = (page: Page, title: string) => historyList(page).getByRole('listitem').filter({ hasText: title });

async function newConversation(page: Page, expectPrompt: RegExp) {
  page.once('dialog', async (dialog) => {
    expect(dialog.message()).toMatch(expectPrompt);
    await dialog.accept();
  });
  await page.getByRole('button', { name: 'New', exact: true }).click();
  await expect(page.getByText('What can I help you with?')).toBeVisible();
}

test.describe('history', () => {
  test.describe.configure({ mode: 'serial' });
  test.use({ baseURL: BASE });
  test.setTimeout(120_000);

  test.beforeAll(async () => {
    workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'langstage-history-'));
    await startServer();
  });

  test.afterAll(async () => {
    await stopServer();
    fs.rmSync(workspace, { recursive: true, force: true });
  });

  test('a cleared conversation is reopened, continued, and survives a restart', async ({ page, browser }) => {
    await page.goto('/');
    // Nothing yet: the list says so instead of being blank.
    await historyButton(page).click();
    await expect(historyList(page).getByText('No conversations yet.')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(historyList(page)).toBeHidden();

    await send(page, 'use a tool MANGO');
    await expect(page.getByText('reply 1 to: use a tool MANGO')).toBeVisible({ timeout: 30_000 });

    // New no longer says the conversation is lost.
    await newConversation(page, /stays in History/);
    await expect(page.getByText('reply 1 to: use a tool MANGO')).toBeHidden();

    // It is in History; opening it brings back the user turn, the tool call and the reply.
    await historyButton(page).click();
    await expect(row(page, 'use a tool MANGO')).toContainText('2 messages');
    await row(page, 'use a tool MANGO').getByRole('button').first().click();
    await expect(historyList(page)).toBeHidden();
    await expect(page.getByText('use a tool MANGO', { exact: true })).toBeVisible();
    await expect(page.getByText('lookup').first()).toBeVisible();
    await expect(page.getByText('reply 1 to: use a tool MANGO')).toBeVisible();

    // The next turn continues on the old thread: the agent counts two user messages.
    await send(page, 'and then?');
    await expect(page.getByText('reply 2 to: and then?')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText('reply 1 to: use a tool MANGO')).toHaveCount(1);
    await historyButton(page).click();
    await expect(row(page, 'use a tool MANGO')).toContainText('Current');
    await expect(row(page, 'use a tool MANGO')).toContainText('4 messages');
    await page.keyboard.press('Escape');

    // Restart the server. The window that has the conversation open reconnects to
    // it, on the same thread: the agent counts three user messages.
    await stopServer();
    await startServer();
    await send(page, 'after the restart');
    await expect(page.getByText('reply 3 to: after the restart')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/Error: the message was not sent/)).toHaveCount(0);

    // A browser with no local state at all finds it in History. It is open in the
    // first window, so it opens read-only here until this window takes it over.
    const context = await browser.newContext({ baseURL: BASE });
    const other = await context.newPage();
    await other.goto('/');
    await expect(other.getByText('What can I help you with?')).toBeVisible();
    await historyButton(other).click();
    await row(other, 'use a tool MANGO').getByRole('button').first().click();
    await expect(other.getByText('reply 3 to: after the restart')).toBeVisible();
    await expect(readOnlyNotice(other)).toContainText('open in another window');
    await continueHere(other).click();
    await expect(readOnlyNotice(other)).toBeHidden();
    await expect(readOnlyNotice(page)).toContainText('open in another window', { timeout: 15_000 });
    await send(other, 'from another browser');
    await expect(other.getByText('reply 4 to: from another browser')).toBeVisible({ timeout: 30_000 });
    await context.close();
  });

  test('a message sent before the stream is up is not lost', async ({ page }) => {
    // Hold every event-stream connection back, so each send below lands in the gap
    // between asking for a session and the server announcing it. A message sent in
    // that gap used to vanish (page load, New) or reach a session the server did
    // not have yet (reopening a conversation).
    await page.route('**/api/stream*', async (route) => {
      await new Promise((r) => setTimeout(r, 1500));
      await route.continue();
    });
    const sendNow = async (text: string) => {
      const input = page.getByPlaceholder('Send a message...');
      await input.fill(text);
      await input.press('Enter');
      await expect(page.getByText(text, { exact: true })).toBeVisible(); // shown at once
    };

    await page.goto('/');
    await sendNow('early bird');
    await expect(page.getByText('reply 1 to: early bird')).toBeVisible({ timeout: 30_000 });

    await newConversation(page, /stays in History/);
    await sendNow('right after new');
    await expect(page.getByText('reply 1 to: right after new')).toBeVisible({ timeout: 30_000 });

    await historyButton(page).click();
    await row(page, 'early bird').getByRole('button').first().click();
    await expect(page.getByText('reply 1 to: early bird')).toBeVisible();
    await sendNow('right after reopening');
    // Reply 2: it went to the reopened thread, not to a new one.
    await expect(page.getByText('reply 2 to: right after reopening')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/Error: the message was not sent/)).toHaveCount(0);
  });

  test('a second browser reads a live conversation, then takes it over once the turn is done', async ({ browser }) => {
    const contextA = await browser.newContext({ baseURL: BASE });
    const a = await contextA.newPage();
    await a.goto('/');
    await send(a, 'slow question'); // the agent takes a few seconds

    const contextB = await browser.newContext({ baseURL: BASE });
    const b = await contextB.newPage();
    await b.goto('/');
    await historyButton(b).click();
    await expect(row(b, 'slow question')).toContainText('Running', { timeout: 15_000 });
    await row(b, 'slow question').getByRole('button').first().click();

    // Read-only while the turn runs: no composer, no takeover.
    const notice = b.getByRole('status').filter({ hasText: 'Read-only.' });
    await expect(notice).toContainText('A turn is running in this conversation');
    await expect(b.getByRole('button', { name: 'Continue here' })).toBeDisabled();
    await expect(b.getByPlaceholder(/Read-only/)).toBeDisabled();
    await expect(b.getByText('slow question', { exact: true })).toBeVisible();

    // The turn finishes in A, complete and unduplicated; B's copy catches up.
    await expect(a.getByText('reply 1 to: slow question')).toBeVisible({ timeout: 30_000 });
    await expect(a.getByText('reply 1 to: slow question')).toHaveCount(1);
    await expect(b.getByText('reply 1 to: slow question')).toBeVisible({ timeout: 15_000 });
    await expect(notice).toContainText('open in another window', { timeout: 15_000 });

    // No turn is running now, so B may take the conversation over. A, still open,
    // becomes the read-only copy: the two never read the stream at the same time.
    await expect(continueHere(b)).toBeEnabled();
    await continueHere(b).click();
    await expect(notice).toBeHidden();
    await expect(readOnlyNotice(a)).toContainText('open in another window', { timeout: 15_000 });
    await send(b, 'follow up');
    await expect(b.getByText('reply 2 to: follow up')).toBeVisible({ timeout: 30_000 });
    await expect(b.getByText('reply 1 to: slow question')).toHaveCount(1);
    await expect(a.getByText('reply 2 to: follow up')).toBeVisible({ timeout: 15_000 });
    await contextA.close();
    await contextB.close();
  });

  test('a second tab of the same browser is read-only, and a reply is never split between tabs (gh #236)', async ({ browser }) => {
    // Two tabs of one browser share localStorage, so the second tab restores the
    // first tab's session id. It used to attach to the same event stream, and the
    // two tabs then got alternate frames of every reply.
    const context = await browser.newContext({ baseURL: BASE });
    const a = await context.newPage();
    await a.goto('/');
    await send(a, 'tab one hello');
    await expect(a.getByText('reply 1 to: tab one hello')).toBeVisible({ timeout: 30_000 });
    await saved(a, 2);

    const b = await context.newPage();
    await b.goto('/');
    await expect(readOnlyNotice(b)).toContainText('open in another window', { timeout: 15_000 });
    await expect(b.getByText('reply 1 to: tab one hello')).toBeVisible();
    await expect(b.getByPlaceholder(/Read-only/)).toBeDisabled();

    // A turn in the first tab reaches it whole: the tool card finishes, the reply
    // arrives once, and the tab is ready for the next message.
    await send(a, 'slow second question');
    await expect(readOnlyNotice(b)).toContainText('A turn is running', { timeout: 15_000 });
    await expect(continueHere(b)).toBeDisabled();
    await expect(a.getByText('reply 2 to: slow second question')).toBeVisible({ timeout: 30_000 });
    await expect(a.getByText('reply 2 to: slow second question')).toHaveCount(1);
    await expect(a.getByText(/is working/)).toHaveCount(0);
    await expect(a.getByPlaceholder('Send a message...')).toBeEnabled();
    await expect(a.getByText('ANSWER for slow second question')).toHaveCount(0); // collapsed, not stuck open
    // The read-only tab caught up from the server, with nothing of the stream.
    await expect(b.getByText('reply 2 to: slow second question')).toBeVisible({ timeout: 15_000 });
    await expect(b.getByText('reply 2 to: slow second question')).toHaveCount(1);

    // The second tab takes the conversation; the first becomes the read-only one.
    await expect(continueHere(b)).toBeEnabled({ timeout: 15_000 });
    await continueHere(b).click();
    await expect(readOnlyNotice(b)).toBeHidden();
    await expect(readOnlyNotice(a)).toContainText('open in another window', { timeout: 15_000 });
    await send(b, 'from the second tab');
    await expect(b.getByText('reply 3 to: from the second tab')).toBeVisible({ timeout: 30_000 });
    await expect(b.getByText('reply 3 to: from the second tab')).toHaveCount(1);
    await expect(a.getByText('reply 3 to: from the second tab')).toBeVisible({ timeout: 15_000 });

    // Reloading the read-only tab doesn't take the stream back.
    await saved(b, 6);
    await a.reload();
    await expect(readOnlyNotice(a)).toContainText('open in another window', { timeout: 15_000 });
    await send(b, 'still here');
    await expect(b.getByText('reply 4 to: still here')).toBeVisible({ timeout: 30_000 });
    await expect(b.getByText('reply 4 to: still here')).toHaveCount(1);
    await context.close();
  });

  test('reloading the page, idle or in the middle of a turn, keeps the conversation whole (gh #236)', async ({ browser }) => {
    const context = await browser.newContext({ baseURL: BASE });
    const page = await context.newPage();
    await page.goto('/');
    await send(page, 'before the reload');
    await expect(page.getByText('reply 1 to: before the reload')).toBeVisible({ timeout: 30_000 });
    await saved(page, 2);

    // Idle: the reloaded page is the same window coming back, not a second one.
    await page.reload();
    await expect(page.getByText('reply 1 to: before the reload')).toBeVisible();
    await expect(page.getByText('Connected', { exact: true })).toBeVisible();
    await expect(readOnlyNotice(page)).toHaveCount(0);

    // Mid-turn: the reply is still seconds away. The page saves between turns only,
    // so the reloaded page starts from the first exchange and has to catch up.
    await send(page, 'slow reload question');
    await expect(page.getByText('slow reload question', { exact: true })).toBeVisible();
    await page.waitForTimeout(1500);
    await page.reload();
    await expect(readOnlyNotice(page)).toHaveCount(0);
    // What was typed is back, and the turn shows as running, with Stop.
    await expect(page.getByText('slow reload question', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/is working/)).toBeVisible();
    await expect(page.getByTitle('Stop')).toBeVisible();
    await expect(page.getByText('reply 2 to: slow reload question')).toBeVisible({ timeout: 30_000 });
    // The whole turn is there, once.
    await expect(page.getByText(/is working/)).toHaveCount(0);
    await expect(page.getByText('slow reload question', { exact: true })).toHaveCount(1);
    await expect(page.getByRole('button', { name: /^lookup/ })).toHaveCount(2);
    await expect(page.getByText('reply 2 to: slow reload question')).toHaveCount(1);
    await expect(page.getByText('reply 1 to: before the reload')).toHaveCount(1);

    // Right after a reply, before the page has saved it: still there after a reload.
    await send(page, 'quick question');
    await expect(page.getByText('reply 3 to: quick question')).toBeVisible({ timeout: 30_000 });
    await page.reload();
    await expect(page.getByText('reply 3 to: quick question')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText('reply 3 to: quick question')).toHaveCount(1);

    // Paused on an approval: the approval is back after a reload, and answering it
    // resumes the turn on the same thread.
    await send(page, 'this needs approval too');
    await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible({ timeout: 30_000 });
    await page.reload();
    await expect(readOnlyNotice(page)).toHaveCount(0);
    await page.getByRole('button', { name: 'Approve' }).click();
    await expect(page.getByText('reply 4 (approve) to: this needs approval too')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText('reply 4 (approve) to: this needs approval too')).toHaveCount(1);
    await context.close();
  });

  test('a conversation waiting on an approval can be reopened and answered', async ({ browser }) => {
    // The approval dialog is modal, so the way to leave a paused conversation is to
    // close the window. Come back from a browser with no local state.
    const contextA = await browser.newContext({ baseURL: BASE });
    const a = await contextA.newPage();
    await a.goto('/');
    await send(a, 'this needs approval');
    await expect(a.getByRole('button', { name: 'Approve' })).toBeVisible({ timeout: 30_000 });
    await contextA.close();

    const contextB = await browser.newContext({ baseURL: BASE });
    const b = await contextB.newPage();
    await b.goto('/');
    await historyButton(b).click();
    // (Once the server has noticed the first window is gone, it is free to open.)
    await expect(row(b, 'this needs approval')).toContainText('Waiting for approval', { timeout: 20_000 });
    await expect(row(b, 'this needs approval')).not.toContainText('another window', { timeout: 20_000 });
    await row(b, 'this needs approval').getByRole('button').first().click();

    // The approval is back, and answering it resumes the turn.
    await b.getByRole('button', { name: 'Approve' }).click();
    await expect(b.getByText('reply 1 (approve) to: this needs approval')).toBeVisible({ timeout: 30_000 });
    await contextB.close();
  });

  const section = (page: Page, who: string) =>
    page.getByRole('region', { name: /^Approval \d of 2$/ }).filter({ hasText: `${who}@example.org` });

  test('parallel approvals are each answered, live and reopened from History (gh #272)', async ({ browser }) => {
    const contextA = await browser.newContext({ baseURL: BASE });
    const a = await contextA.newPage();
    await a.goto('/');
    await send(a, 'parallel one');
    await expect(section(a, 'alice')).toBeVisible({ timeout: 30_000 });
    await expect(section(a, 'bob')).toBeVisible();
    // Answering one keeps the dialog open, and the answer can be changed.
    await section(a, 'alice').getByRole('button', { name: 'Reject' }).click();
    await expect(a.getByText('1 of 2 answered')).toBeVisible();
    await a.getByRole('button', { name: 'Change' }).click();
    await section(a, 'alice').getByRole('button', { name: 'Approve' }).click();
    await section(a, 'bob').getByRole('button', { name: 'Reject' }).click();
    await expect(a.getByText('alice: approve')).toBeVisible({ timeout: 30_000 });
    await expect(a.getByText('bob: reject')).toBeVisible();

    await send(a, 'parallel two');
    await expect(section(a, 'bob')).toBeVisible({ timeout: 30_000 });
    await contextA.close();

    const contextB = await browser.newContext({ baseURL: BASE });
    const b = await contextB.newPage();
    await b.goto('/');
    await historyButton(b).click();
    await expect(row(b, 'parallel one')).toContainText('Waiting for approval', { timeout: 20_000 });
    await expect(row(b, 'parallel one')).not.toContainText('another window', { timeout: 20_000 });
    await row(b, 'parallel one').getByRole('button').first().click();
    await section(b, 'bob').getByRole('button', { name: 'Approve' }).click();
    await section(b, 'alice').getByRole('button', { name: 'Reject' }).click();
    await expect(b.getByText('alice: reject')).toBeVisible({ timeout: 30_000 });
    await expect(b.getByText('bob: approve')).toBeVisible();
    await contextB.close();
  });

  test('a Board task with parallel approvals can be answered (gh #272)', async ({ page, request }) => {
    const created = await request.post('/api/tasks', { data: { title: 'Both mails', prompt: 'parallel task' } });
    const { task_id } = await created.json();
    await page.goto('/');
    await page.getByRole('button', { name: /^Board/ }).click();
    await page.getByText('Both mails').first().click();
    await section(page, 'alice').getByRole('button', { name: 'Approve' }).click({ timeout: 30_000 });
    // The modal re-reads the task every 1.5 s; the answer so far must survive that.
    await page.waitForTimeout(2_000);
    await expect(page.getByText('1 of 2 answered')).toBeVisible();
    await section(page, 'bob').getByRole('button', { name: 'Approve' }).click();
    await expect(page.getByText('bob: approve').first()).toBeVisible({ timeout: 30_000 });
    expect((await (await request.get(`/api/tasks/${task_id}`)).json()).state).toBe('done');
  });

  test('rich inline content comes back after a reload while paused, and from History (gh #265)', async ({ browser }) => {
    const context = await browser.newContext({ baseURL: BASE });
    const page = await context.newPage();
    const rich = page.locator('iframe[srcdoc*="HELLO-RICH"]');
    await page.goto('/');
    await send(page, 'rich approval');
    await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible({ timeout: 30_000 });
    await expect(rich).toHaveCount(1);
    await saved(page, 2);

    // The chat is rebuilt from the server's transcript: the HTML is still drawn.
    await page.reload();
    await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible({ timeout: 30_000 });
    await expect(rich).toHaveCount(1);
    await page.getByRole('button', { name: 'Approve' }).click();
    await expect(page.getByText('reply 1 (approve) to: rich approval')).toBeVisible({ timeout: 30_000 });
    await saved(page, 3);

    await newConversation(page, /stays in History/);
    await expect(rich).toHaveCount(0);
    await historyButton(page).click();
    await row(page, 'rich approval').getByRole('button').first().click();
    await expect(page.getByText('reply 1 (approve) to: rich approval')).toBeVisible();
    await expect(rich).toHaveCount(1);
    await context.close();
  });

  test('a conversation is deleted for good, with a warning first', async ({ page, request }) => {
    await page.goto('/');
    await send(page, 'delete me please');
    await expect(page.getByText('reply 1 to: delete me please')).toBeVisible({ timeout: 30_000 });
    await newConversation(page, /stays in History/);

    await historyButton(page).click();
    const target = row(page, 'delete me please');
    await expect(target).toBeVisible();
    const before = await (await request.get('/api/conversations')).json();
    const id = before.conversations.find((c: { title: string }) => c.title === 'delete me please').thread_id;

    // Dismissing the warning deletes nothing.
    page.once('dialog', (dialog) => dialog.dismiss());
    await target.hover();
    await target.getByRole('button', { name: /^Delete conversation/ }).click();
    await expect(target).toBeVisible();

    page.once('dialog', async (dialog) => {
      expect(dialog.message()).toContain("for good and can't be recovered");
      await dialog.accept();
    });
    await target.getByRole('button', { name: /^Delete conversation/ }).click();
    await expect(target).toHaveCount(0);
    expect((await request.get(`/api/conversations/${id}`)).status()).toBe(404);

    // Deleting the conversation that is on screen starts a fresh one.
    await page.keyboard.press('Escape');
    await send(page, 'delete the current one');
    await expect(page.getByText('reply 1 to: delete the current one')).toBeVisible({ timeout: 30_000 });
    await historyButton(page).click();
    const current = row(page, 'delete the current one');
    await expect(current).toContainText('Current');
    page.once('dialog', (dialog) => dialog.accept());
    await current.hover();
    await current.getByRole('button', { name: /^Delete conversation/ }).click();
    await expect(current).toHaveCount(0);
    await expect(page.getByText('What can I help you with?')).toBeVisible();
  });

  test("the agent's progress updates show while it works, and are not kept", async ({ page }) => {
    await page.goto('/');
    await send(page, 'report progress');
    await expect(page.getByRole('status').filter({ hasText: /^checked [2-7]\/8 packages$/ })).toBeVisible({
      timeout: 30_000
    });
    await expect(page.getByText('reply 1 to: report progress')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/checked \d\/8 packages/)).toHaveCount(0);
    await saved(page, 2);
    await page.reload();
    await expect(page.getByText('reply 1 to: report progress')).toBeVisible();
    await expect(page.getByText(/checked \d\/8 packages/)).toHaveCount(0);
  });
});
