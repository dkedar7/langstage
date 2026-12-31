# LangStage

**A web app for your LangGraph agent, with no front-end code.** Point it at a compiled graph from [LangGraph](https://github.com/langchain-ai/langgraph) or [deepagents](https://github.com/langchain-ai/deepagents) and you get a chat with live tool calls, a file browser, a task board and schedules.

<p align="center">
  <img src="https://raw.githubusercontent.com/dkedar7/langstage/main/assets/header.svg" alt="langstage — the web stage for your LangGraph agent" width="100%" />
</p>

- **Approvals that wait for you.** When your graph calls `interrupt()`, the chat shows what the agent wants to do. The question is still there after you reload the page or restart the server.
- **Work that runs without you.** Give a task to a background copy of the agent, or put it on a schedule, and answer its questions from the board.
- **Your graph stays as it is.** No decorators or message handlers. Any `CompiledGraph` works, including a multi-agent supervisor.
- **One agent, several places.** The same file also runs in [JupyterLab, the terminal and VS Code](#every-stage-for-your-langgraph-agent).

<p align="center">
  <img src="https://dkedar7.github.io/langstage-docs/assets/demos/web.gif" alt="Animated demo: the web app streams a reply with a tool call, then runs a task delegated from the Board tab" width="800" />
</p>

<p align="center"><sub>The keyless demo agent (<code>langstage run -a langstage_core.demo.tools:graph</code>), recorded by CI against the latest release. <a href="https://dkedar7.github.io/langstage-docs/stages/web/">Docs for the web stage</a></sub></p>

## Quick start

```bash
pip install langstage
```

A complete agent, no API key needed. It asks before it acts, and Reject stops it:

```python
# my_agent.py
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import interrupt

def refund(state):
    if interrupt({"question": "Send the refund?", "amount": "40 EUR"}):  # True or False
        return {"messages": [AIMessage("Refund sent.")]}
    return {"messages": [AIMessage("Cancelled, nothing was sent.")]}

builder = StateGraph(MessagesState)
builder.add_node("refund", refund)
builder.add_edge(START, "refund")
builder.add_edge("refund", END)
agent = builder.compile()
```

```bash
langstage run --agent my_agent.py:agent
```

Your browser opens the app. Send any message, and the agent asks before it sends the refund.

To look around without writing an agent, run `langstage run --demo`: the full app with a built-in echo agent, also without a key.

📖 **Full documentation:** <https://dkedar7.github.io/langstage-docs/>. Choosing between tools? [LangStage, Chainlit or Agent Chat UI?](https://dkedar7.github.io/langstage-docs/chat-ui-comparison/) compares the same agent on each.

> **Note:** running `langstage run` with no `--demo` and no `--agent` falls
> back to the built-in default agent, which requires the `deepagents` extra.
> Install it with `pip install "langstage[deepagents]"`.

## Features

- **Chat** with real-time token streaming over Server-Sent Events (`GET /api/stream` + `POST /api/chat`)
- **Tool call visualization** — inline display of arguments, results, duration, and status
- **Reasoning** — a reasoning model's chain-of-thought streams into a collapsed "Thinking" block above its answer
- **Rich inline content** — HTML, Plotly charts, images, DataFrames, PDFs, and JSON rendered directly in the chat
- **Math** — TeX in a reply or a Canvas note renders as math: `\( … \)` inline, `\[ … \]` and `$$ … $$` as display. A single `$` is left alone, so "$5 and $10" stays money, and a formula that isn't valid TeX shows as written. KaTeX is bundled (no CDN) and loads with the first formula.
- **Canvas panel** — persistent report surface for charts, tables, diagrams, images, and narrative markdown. Opt-in via `CanvasMiddleware`; auto-detected by the UI.
- **File browser** — workspace file tree with syntax-highlighted viewer and live file change detection
- **File mentions** — type `@` in the chat to pick a workspace file, use **Mention in chat** in the file browser, or drop a file on the chat to upload and mention it. See [Mention files in the chat](#mention-files-in-the-chat).
- **Plan** — sidebar todo list with progress bar, synced with agent `write_todos` calls (the **Plan** tab)
- **Async task board** — delegate tasks to background copies of the agent and track them on a Kanban board (`queued → ongoing → review → done`); click a task to live-tail its stream, answer human-in-the-loop pauses (approve, reject, edit or respond, whichever the interrupt allows), and send follow-ups. The agent can also spawn its own async sub-tasks. See [Task board](#task-board).
- **History** — reopen, continue or delete past conversations from any browser. They are read from the agent's checkpointer, so they are there after **New**, after a restart, and on a second machine. See [History](#history).
- **Human-in-the-loop** — interrupt dialog for reviewing and approving agent actions, or typing an answer when the agent asks a question. Each argument is shown as text with its real line breaks, characters you can't see (a tab, a zero-width space, a right-to-left override) are marked, and a long one says how much there is. **Edit** on an action gives each argument its own box, or **Edit as JSON** to add or remove one; **Approve** then sends your edit (the button reads "Approve with edits") and approves the other actions as shown. When parallel branches each wait on an approval, the dialog has a section for each and the turn continues once you have answered them all (over REST, send `decisions` as `{interrupt_id: [...]}`)
- **Slash commands** — `/save-workflow`, `/create-workflow`, and `/run-workflow` with autocomplete
- **Print / export** — print conversations via browser Print dialog with optimized CSS
- **Token usage** — cumulative counter with per-turn breakdown chart, from the `usage_metadata` your model reports
- **Authentication** — optional HTTP Basic Auth for all endpoints (except the health probe)
- **Health checks** — `GET /api/health` (liveness, JSON, auth-exempt) and `?ready=1` (readiness: 200 only if the agent is a **runnable** graph and the task store is reachable, else 503) for reverse proxies, k8s, and uptime monitors
- **Theming** — light, dark, and system-auto modes
- **Customization** — title, subtitle, welcome message, agent name, and custom icon

## More ways to run it

### From Python

```python
from langstage import CoworkApp

app = CoworkApp(
    agent=your_langgraph_agent,  # Any LangGraph CompiledGraph
    workspace="./workspace",
    title="My Agent",
)
app.run()
```

### From CLI

```bash
# Point to a Python file exporting a LangGraph agent
langstage run --agent my_agent.py:agent --workspace ./workspace

# With options
langstage run --agent my_agent.py:agent --port 8080 --theme dark --title "My Agent"
```

### Shorthand

```python
from langstage import run_app

run_app(agent=your_agent, workspace="./workspace")
```

### From a Jupyter notebook

The **same** `app.run()` works in a notebook — no threads, no `nest_asyncio`, no extra code. LangStage sees the kernel's running event loop and serves on a background thread, returning a handle immediately, so the cell doesn't block and the kernel stays interactive:

```python
from langstage import CoworkApp

app = CoworkApp(agent=your_agent, workspace="./workspace")
server = app.run()      # -> LangStage running at http://localhost:8050

# ... keep using the notebook; the app is live in another tab ...

server.stop()           # shut it down when you're done
```

In a plain script or via the CLI, `run()` blocks exactly as it always has.

Working directory: in a script or via the CLI, `run()` makes the workspace the process working directory, so a bring-your-own agent's relative file writes land where the file browser shows them. In a notebook the kernel's working directory is left alone, so your own cells' relative paths keep resolving against the notebook's folder. The bundled agent's file tools use the absolute workspace path either way.

### Enabling the Canvas

The canvas is opt-in. Attach `CanvasMiddleware` to your agent and the Canvas tab appears in the UI automatically:

```python
from deepagents import create_deep_agent
from langstage import CoworkApp
from langstage.middleware import CanvasMiddleware

agent = create_deep_agent(
    tools=[...],
    middleware=[CanvasMiddleware()],   # <-- adds canvas tools + report guidance
    ...
)

CoworkApp(agent=agent, workspace="./workspace").run()
```

The middleware injects five tools (`add_to_canvas`, `update_canvas_item`, `remove_canvas_item`, `add_canvas_section`, `reorder_canvas`) and appends report-building instructions to the system prompt at each model call. Canvas items persist to `.canvas/canvas.md` in the workspace.

To force the tabs on/off regardless of middleware: `--show-canvas/--no-show-canvas`, `--show-files/--no-show-files`, or the Python-API `show_canvas` / `show_files` kwargs.

## Bring your own agent

Point `--agent` at any compiled LangGraph graph — `langstage run --agent my_agent.py:graph`. Most of the UI works immediately; a few features light up when your agent follows a convention or carries a tool.

**Works out of the box (no agent changes):** chat with token streaming, tool-call visualization, the file browser, the **task board** (delegate any agent from the UI), and **schedules**.

**Auto-handled:** if your graph has no checkpointer, LangStage attaches one so conversation memory, human-in-the-loop interrupts, and the task review gate work. When the server starts, that auto-attached saver is upgraded to a durable SQLite checkpointer at `<workspace>/.langstage/checkpoints.db`, so conversations, pending interrupts, and the review gate survive a restart. (If SQLite can't be opened, it stays in memory and logs a warning.) A checkpointer you supply yourself is always used as-is.

**Unlock the rest:**

| Feature | How |
| --- | --- |
| **Plan** tab populates | agent exposes `write_todos` (for example via DeepAgents `TodoListMiddleware`) |
| **Rich inline content** (charts, images, DataFrames, HTML) | add the bundled tool (`from langstage.tools import display_inline`; the agent calls it with a file, `display_inline(file_path="report.csv")`), or have any tool return the `display_inline` shape: a dict (or its JSON) with `display_type` (`html`, `image`, `plotly`, `dataframe`, `pdf`, `json`) and `data` |
| **Canvas** tab | attach `CanvasMiddleware` to your agent |
| **Agent self-delegation + agent-created schedules** | add the host tools — `from langstage import LANGSTAGE_TOOLS` → `tools=[*my_tools, *LANGSTAGE_TOOLS]` |
| **Human-in-the-loop review** | use LangGraph `interrupt()` (or deepagents `interrupt_on=...`). Your own `interrupt()` returns `True` for Approve, `False` for Reject and the typed text for Respond; add `"allowed_decisions": ["approve", "reject"]` to its payload to get `{"decisions": [...]}` instead |

**Preflight your agent** with the built-in doctor — it loads your spec and reports exactly what will and won't light up:

```bash
langstage check --agent my_agent.py:graph
```

Without `--agent`, `check` and `chat` use the same agent `run` serves: the one configured with `LANGSTAGE_AGENT_SPEC` or `[agent] spec` in `langstage.toml`, or with nothing configured, the built-in default agent (which needs the `deepagents` extra).

```
[ ok ] loads
[ ok ] checkpointer: SQLite at <workspace>/.langstage/checkpoints.db, attached by LangStage (durable)
[ ok ] history: past conversations are listed from the checkpointer
[warn] no CanvasMiddleware - Canvas hidden (attach it to enable)
[ ok ] write_todos present - Plan tab will populate
[warn] async task tools not found - add `from langstage import LANGSTAGE_TOOLS` ...
```

The static checks are fast and need no API key. Add **`--live`** to also run one real
turn and fail (exit 1) if the agent errors — a true CI readiness gate that catches a
bad key or a tool that fails at runtime, which the static checks can't:

```bash
langstage check --agent my_agent.py:graph --live
```

Add **`--json`** for a machine-readable object (same exit codes) so CI can gate on any
individual finding, not just the coarse pass/fail — for example, fail the build unless the
agent loads **and** Canvas is wired:

```bash
langstage check --agent my_agent.py:graph --json \
  | jq -e '.loads and .checks.canvas.ok' > /dev/null
```

`langstage config --json` likewise emits the resolved config (each field's value + source,
plus the TOML files read, including one that was found but is malformed), so a deploy step
can assert a container resolved its env / `langstage.toml` the way it was meant to. Its
`issues` list names everything that was ignored or degraded: a malformed `langstage.toml`,
a malformed or invalid value (a bad port, an unknown theme), an unknown key.
`langstage config --strict` exits 1 when that list isn't empty, so CI can gate on it.

### Exit codes

Every `langstage` command uses the LangStage family's exit codes
([langstage-core ADR 0007](https://github.com/dkedar7/langstage-core/blob/main/docs/adr/0007-family-exit-codes.md)),
so a CI gate reads them the same way here as in the other LangStage surfaces:

| Code | Meaning | Examples |
|---|---|---|
| `0` | success | `run` exits cleanly, `check` passes, `chat` completes a turn |
| `1` | failure | no agent configured, an agent that won't load, a failed `check` / `check --live`, `config --strict` with issues, `chat` turn error, `run` can't start (including a busy port) |
| `2` | paused on a human-in-the-loop interrupt | `chat` ends waiting for an approval or answer |
| `64` | usage error | an unknown option or command, an invalid `--port` / `--theme`, `--demo` with `--agent` |

## Mention files in the chat

Type `@` in the chat input to pick a file or folder from the workspace. The list narrows as you type (`@sal` finds `data/sales.csv`, and `@q3 draft` finds `reports/q3/draft.md`). Arrow keys choose, **Enter** or **Tab** inserts, **Escape** closes. In the file browser, the `@` button on a file row, or **Mention in chat** in the right-click menu, inserts that path at the chat cursor.

**Drop a file on the chat** to upload it into the folder the Files tab shows and mention it. The message isn't sent until you press Enter. An existing file is never replaced; the upload is saved as `name (1).ext` instead.

**What the agent sees.** A mention is plain text: the workspace-relative path in backticks, such as `` `data/sales.csv` ``. The file's contents are not added to the message. Your agent runs with the workspace root as its working directory, so the path opens as written, with no agent changes. Paths are relative to the workspace root even when the Files tab has a subfolder open.

The picker leaves out dot folders such as `.git` and `.langstage`, and the folders the file tree hides (`node_modules`, `.venv`, …). Mentions and dropping are off when the Files tab is hidden (`--no-show-files`) and in a read-only conversation.

REST: `GET /api/files/search?q=sal&limit=50` returns `{"query", "results": [{"path", "name", "is_dir"}], "truncated"}`. The walk is bounded (50,000 entries or one second), never leaves the workspace, and sets `truncated` when it stops early. `POST /api/files/upload?path=dir/&unique=true` stores a copy under a new name instead of replacing a file and returns the path it wrote.

## History

Every chat is checkpointed under its session id, so it outlives the page that started it. **History**, next to **New** in the header, lists those conversations newest first, titled by their first message. Click one to bring back its messages, tool calls (with any chart, table or HTML drawn under them) and reasoning, and your next message continues it on the same thread. **New** starts a fresh conversation and leaves the current one in History.

- **From any browser.** The list comes from the server, not from the browser's storage, so a second browser or machine sees the same conversations.
- **One window at a time.** One window reads a conversation's event stream, so a reply is never split between two. A conversation that is open in another window, or has a turn running, opens **read-only**: you see a copy that refreshes as it changes. A second tab of the same browser counts as another window. **Continue here** moves the conversation to the window you click it in, once no turn is running, and the window that had it becomes the read-only copy.
- **A reload is the same window.** Reloading the page, or a dropped connection coming back, carries on with the conversation. The page catches up from the server on load: a turn that was running shows as running and is complete when it ends, and an approval it was paused on is shown again.
- **Paused on an approval.** A conversation that was waiting for you to approve an action shows the approval again when you reopen it, and answering resumes the turn.
- **Delete is permanent.** The trash icon removes the conversation from the checkpointer after a confirmation. A conversation with a turn running can't be deleted until the turn is stopped.
- **What isn't restored.** Per-turn timings, token counts and the Plan tab's todo list live in the browser while a conversation is open; a reopened conversation starts those from zero.
- **Tasks and schedules are not listed.** Their runs are on the Board.

**Your own checkpointer.** History needs a checkpointer that can list threads (`alist`) and, for delete, remove one (`adelete_thread`). LangGraph's SQLite, Postgres and in-memory savers can. If yours can't list, the History button is hidden and **New** warns that the conversation can't be reopened; if it can't delete, the trash icon is hidden. `langstage check` says which applies. With an in-memory checkpointer the list lasts until the server stops.

**Large databases.** The server reads the checkpoint database once at startup, in the background, to find the conversations; the newest appear first. On a 150 MB database (300 threads) that takes about 20 seconds, during which turns run normally. After that the list is served from memory. LangStage's own SQLite checkpointer is read through a second connection; a checkpointer you supply is read through itself, so with a large database of your own a turn started during that first read may wait for it.

**Access.** Anyone who can reach the server can read and delete every past conversation, exactly as they can browse the workspace files. Keep the default `localhost` bind, or set `--auth-password`.

REST: `GET /api/conversations` (`limit`, `offset`), `GET /api/conversations/{id}` (the transcript), `POST /api/conversations/{id}/open` (take it over before attaching `GET /api/stream?session_id={id}`; 409 while it is busy; with `?takeover=true` a window that has it open is made to let go, and only a running turn is a 409) and `DELETE /api/conversations/{id}`. A conversation started over REST with `POST /api/chat/complete` is listed like any other.

## Task board

The **Board** tab turns LangStage into a lightweight agent control room: delegate a task and it runs on a background copy of your agent while you keep chatting. No extra infrastructure — tasks are persisted in a local SQLite file (the board survives a restart) and executed by an in-process worker pool, built on the [`langstage-core`](https://github.com/dkedar7/langstage-core) task engine.

- **Delegate** from the Board tab (or let the agent delegate to itself — see below). A task moves `queued → ongoing → review → done`; cancel or retry from any card.
- **Open a task** (click its card) to **live-tail the agent's full event stream** — content, reasoning and tool calls, rendered like the chat. A task paused for human review shows what the agent asked, with the same controls as the chat's approval dialog: Approve, Reject, Edit and Respond, each shown when the interrupt allows it. Or send a finished task a **follow-up**.
- **Agent self-delegation** — the default agent carries five tools (`start_async_task`, `check_async_task`, `list_async_tasks`, `update_async_task`, `cancel_async_task`) so it can spawn async sub-tasks; spawned tasks are linked to their parent on the board. Add them to a custom agent with:

  ```python
  from langstage_core.tasks import TASK_TOOLS
  agent = create_deep_agent(tools=[*your_tools, *TASK_TOOLS], ...)
  ```

- **Scheduled runs** (the Schedules tab) enqueue onto the same board, and are saved in the same SQLite file, so schedules survive a restart too. Fires missed while the server was down are not replayed; each schedule resumes at its next time.
- **Cron is interpreted in UTC.** `0 9 * * *` fires at **09:00 UTC** — so scheduled runs are stable regardless of the host's timezone (and don't shift with DST) — and the Schedules tab shows `next` / `last` times in UTC to match, with the hour-specific presets labeled `9am UTC`. `next_run` in `GET /api/cron` is already an explicit UTC timestamp (`…+00:00`).
- **A schedule never overlaps its own run.** If the previous fire's task is still queued, running, or **awaiting human review**, the next *automatic* fire is skipped (the schedule row shows `skipped: previous run still …`) instead of piling up duplicate tasks. This matters when the scheduled agent has a human-in-the-loop gate — e.g. the default agent gates `bash` — because such a run parks at **review** on the board for you to approve, and the schedule waits for you rather than stacking stuck reviews. Manual **Run now** bypasses this. `GET /api/cron` surfaces each schedule's `last_task_id` + `last_run_state` so a client can flag one awaiting review.

Task REST API: `GET /api/tasks`, `POST /api/tasks` (delegate), `GET /api/tasks/{id}/events`, and `POST /api/tasks/{id}/{cancel,retry,resume,message}`. Concurrency is bounded by `LANGSTAGE_TASK_CONCURRENCY` (default 3). Every task runs the agent the server was started with: `POST /api/tasks` rejects a non-null `agent_spec` with 422 rather than loading another agent over REST.

Schedules (cron) REST API: `GET /api/cron`, `POST /api/cron` (create), `DELETE /api/cron/{id}`, and `POST /api/cron/{id}/run` (run now → enqueues a task). (The Schedules tab drives these; note the path is `/api/cron`, not `/api/schedules`.) `POST /api/cron` takes exactly `name`, `cron`, and `prompt`; any other field, including `enabled`, is rejected with 422. Schedules can't be paused: delete one and create it again later.

> **Single-process:** run one server per workspace, with one worker. A second `langstage run` in the same workspace exits with a message. The atomic task claim and the worker pool are scoped to one process; multiple uvicorn workers would double-run tasks.

## Configuration

Configuration priority (highest wins): **Python args > CLI args > environment variables > project `langstage.toml` (nearest at or above the working directory) > global `~/.langstage/config.toml` > defaults**.

There are **two** TOML layers, not one — both are read and deep-merged, with the project file winning key-by-key over the global file:

- **Project `langstage.toml`** — the nearest `langstage.toml` found by walking **up** the directory tree from your current working directory (the way `git` finds `.git`). A file in a *parent* directory therefore configures every `langstage` run beneath it. Discovery is anchored to the working directory, **not** to `--workspace`: a `langstage.toml` sitting inside the workspace directory is *not* read unless that directory is also at or above your cwd.
- **Global `~/.langstage/config.toml`** — a per-user file applied to every invocation. Set `LANGSTAGE_CONFIG_HOME` to relocate the directory it lives in (the file is always named `config.toml` inside that directory). Legacy `~/.deepagents/config.toml` and `DEEPAGENTS_CONFIG_HOME` are still honored as deprecated fallbacks, as are a project-level `deepagents.toml` and the `DEEPAGENT_*` env vars (the canonical `LANGSTAGE_*` names win when both are set).

Because a parent-directory or global file can silently set things like `auth.password` or `server.host` for *every* invocation under that tree, never assume config comes only from `./langstage.toml`. When a value isn't what you expect, print the resolved configuration (each value, the source **file** it won from, and the env var / `langstage.toml` key that sets it):

```bash
langstage --show-config
```

**Scaffold a config file** with the inverse command. `langstage init` writes a fully-commented `langstage.toml` — every option present but commented out, grouped into its TOML section and annotated with its env-var equivalent — so you never have to guess the section nesting:

```bash
langstage init                 # write ./langstage.toml (refuses if it exists)
langstage init --force         # overwrite
langstage init --path ./cfg/   # target a directory or file
```

Only a file named `langstage.toml` at or above the directory you run `langstage` from is discovered (see above), so `init --path ./cfg/` writes a file that is read when you run from `cfg/`, not from the current directory. `init` prints a note when the file it wrote won't be discovered from where you ran it. Keys whose default is unset or auto (`agent.spec`, `ui.show_canvas`, `ui.show_files`) are shown with an example value and marked `example` on the line; leave them commented to keep the default.

`init` is generated from the same field table `config` reads, so the two stay in lockstep — a `config → init → config` round-trip is exact.

| Option | CLI Flag | Env Var | Default |
|--------|----------|---------|---------|
| Agent spec | `--agent` | `LANGSTAGE_AGENT_SPEC` | Built-in default agent (requires `deepagents` extra — see Quick Start) |
| Workspace | `--workspace` | `LANGSTAGE_WORKSPACE_ROOT` | `.` |
| Host | `--host` | `LANGSTAGE_HOST` | `localhost` |
| Port | `--port` | `LANGSTAGE_PORT` | `8050` |
| Debug | `--debug` | `LANGSTAGE_DEBUG` | `false` |
| Title | `--title` | `LANGSTAGE_TITLE` | Agent's `.name` or `"LangStage"` |
| Subtitle | `--subtitle` | `LANGSTAGE_SUBTITLE` | `""` (hidden when unset) |
| Welcome message | `--welcome-message` | `LANGSTAGE_WELCOME_MESSAGE` | _(empty)_ |
| Theme | `--theme` | `LANGSTAGE_THEME` | `auto` |
| Agent name | `--agent-name` | `LANGSTAGE_AGENT_NAME` | Agent's `.name` or `"Agent"` |
| Icon URL | `--icon-url` | `LANGSTAGE_ICON_URL` | _(none)_ |
| Auth username | `--auth-username` | `LANGSTAGE_AUTH_USERNAME` | `admin` |
| Auth password | `--auth-password` | `LANGSTAGE_AUTH_PASSWORD` | _(none — auth disabled)_ |
| Save workflow prompt | `--save-workflow-prompt` | `LANGSTAGE_SAVE_WORKFLOW_PROMPT` | _(built-in)_ |
| Run workflow prompt | `--run-workflow-prompt` | `LANGSTAGE_RUN_WORKFLOW_PROMPT` | _(built-in, use `{filename}`)_ |
| Create workflow prompt | `--create-workflow-prompt` | `LANGSTAGE_CREATE_WORKFLOW_PROMPT` | _(built-in)_ |
| Custom CSS | `--custom-css` | `LANGSTAGE_CUSTOM_CSS` | _(none)_ — see [Custom CSS Theming](#custom-css-theming) |
| Show Canvas tab | `--show-canvas/--no-show-canvas` | `LANGSTAGE_SHOW_CANVAS` | Auto — on when `CanvasMiddleware` is attached |
| Show Files tab | `--show-files/--no-show-files` | `LANGSTAGE_SHOW_FILES` | `true` |
| Task concurrency | _(env / `langstage.toml` only)_ | `LANGSTAGE_TASK_CONCURRENCY` | `3` |
| `execute_python` memory limit (MB, default agent) | _(env only)_ | `LANGSTAGE_CELL_MEMORY_LIMIT_MB` | `512` |
| CORS origins | _(env / `langstage.toml` `[server] cors_origins` only)_ | `LANGSTAGE_CORS_ORIGINS` | _(empty — loopback origins only)_. Comma-separated origins granted credentialed cross-origin access; `*` allows any origin with credentials off |
| Allowed hosts | _(env / `langstage.toml` `[server] allowed_hosts` only)_ | `LANGSTAGE_ALLOWED_HOSTS` | _(empty — loopback names only)_. Extra `Host` names a loopback-bound server answers to, comma-separated; `*.example.org` matches its subdomains; `*` turns the check off |

> **Exposing the server to the network?** The default `localhost` bind is reachable only from the same machine. If you bind a non-loopback host (`--host 0.0.0.0`, or a concrete LAN address) to reach it from elsewhere, **set `--auth-password`** (or `LANGSTAGE_AUTH_PASSWORD`) — otherwise the *entire* REST surface (chat, every past conversation, the workspace file browser with read/write/delete/upload, and the task board) is reachable, unauthenticated, by anyone on the network. LangStage prints a startup warning in that case but still starts; the safest alternative is to keep the `localhost` bind and reach it over an SSH tunnel.

> **Requests for other host names are refused (DNS rebinding).** When the server is bound to a loopback address (the default `localhost`), it answers only to `localhost`, `127.0.0.1`, `[::1]`, `*.localhost` and the bind host; any other `Host` header gets `403`, for every method. That stops a site that re-points its own name at 127.0.0.1 from reading your workspace. Behind a reverse proxy that forwards the public host name (Caddy and Traefik do by default), add that name to `allowed_hosts`. nginx's plain `proxy_pass` sends `127.0.0.1:<port>` and needs nothing. Non-loopback binds are unchanged.

> **Cross-site requests are refused.** A web page on another site can't change your workspace or start a run through this server, even with no password: every state-changing request (`POST`/`PUT`/`PATCH`/`DELETE`) that a browser marks as cross-site gets `403`. That means an `Origin` header other than the server's own origin or one the CORS setting allows (loopback origins by default, or exactly what `LANGSTAGE_CORS_ORIGINS` lists), including `Origin: null`, or `Sec-Fetch-Site: cross-site`/`same-site` with no `Origin`. CORS alone only stops a foreign page *reading* responses; a plain HTML form POST needs no preflight. The app's own pages and the origins you list keep working, and so do clients that send neither header (curl, scripts, the CLI). `GET` routes and the SSE stream are unaffected. The check applies with `--auth-password` too, since a browser resends saved credentials on a cross-site form.

## Slash Commands

Type `/` in the chat input to access built-in commands:

| Command | Description |
|---------|-------------|
| `/save-workflow` | Capture the current conversation as a reusable workflow in `./workflows/` |
| `/create-workflow` | Create a new workflow from scratch — prompts for a topic description |
| `/run-workflow` | Execute a saved workflow — shows an autocomplete dropdown of `.md` files from `./workflows/` |

All commands support inline arguments:

```
/save-workflow focus on the data cleaning steps
/create-workflow daily sales report pipeline
/run-workflow etl-pipeline.md skip step 3
```

The prompt templates behind each command are configurable via Python API, CLI flags, or environment variables (see Configuration table above).

## Tool extractors

An extractor turns a tool's result into a structured `extraction` frame. Pass them to
`CoworkApp` under `stream_parser_config` (the argument keeps its pre-1.0 name; `extractors`
is the key it uses, and the old stream-parser keys are accepted and ignored):

```python
from langstage_core.demo.tools import DemoLookupExtractor  # a small working example

app = CoworkApp(
    agent=agent,
    stream_parser_config={"extractors": [DemoLookupExtractor()]},
)
```

An extractor implements langstage-core's `ToolExtractor` protocol (`tool_name`,
`extracted_type`, `extract(content)`). The built-ins are listed under
[What's in the box](https://github.com/dkedar7/langstage-core#whats-in-the-box).

## Custom CSS Theming

Override the UI's color scheme with your own CSS file. LangStage exposes its
theme as CSS custom properties, so you can restyle without fighting
specificity:

```css
/* theme.css */
:root {
  --color-primary: #0077b6;
  --color-surface: #f8fbff;
}

.dark {
  --color-surface: #0a1628;
}
```

Point LangStage at the file via `--custom-css`, `LANGSTAGE_CUSTOM_CSS`, or
`custom_css` in `langstage.toml`:

```bash
langstage run --demo --custom-css ./theme.css
```

The file is served at `/api/custom-css` and injected into the UI. When set
via `--custom-css`, the path must exist (validated at startup); when set via
the env var, config file, or Python API, a missing file just logs a warning
and the default theme is used instead.
A relative path in `langstage.toml` resolves against that file's directory, so
the theme applies from any subdirectory of the project; a flag or env value is
relative to the working directory. `~` is expanded everywhere.

## Troubleshooting

### Files the agent creates don't show up in the file browser

If the agent's `bash`/file tools appear to write somewhere other than the
workspace shown in the UI's file browser, you're likely on
`langstage < 0.12.2`. Before that version, `--workspace`,
`langstage.toml`'s `[workspace] root`, and the Python `workspace=` kwarg
only configured the file browser — the agent's own tools kept running in
whatever directory the server was launched from, so files the agent wrote
would silently land outside the workspace and never appear in the browser.

**Fix:** `pip install --upgrade langstage` (0.12.2+ threads the resolved
workspace into the agent's tools too, not just the file browser).

**Verify it's working:** ask the agent to run `pwd` and confirm the
reported path matches your configured workspace. If you're not ready to
upgrade, `LANGSTAGE_WORKSPACE_ROOT` reached the agent's tools correctly
even on the affected versions, so setting it directly is a safe fallback.

## Architecture

```
Browser  <--SSE / REST-->  FastAPI  <--SessionAdapter (AG-UI bridge, langstage-core)-->  LangGraph Agent
                              |
   chat (Server-Sent Events):  GET /api/stream?session_id=...   (event stream)
                               POST /api/chat {session_id, content}
   other REST APIs:            /api/config
                               /api/files/tree
                               /api/files/read?path=...   (also: preview, download, upload, mkdir, delete)
                               /api/canvas/items
                               /api/conversations   (past chats, from the checkpointer)
                               /api/cron        (schedules)
                               /api/tasks       (async task board)
```

**Stack**: Python (FastAPI, chat over Server-Sent Events) backend, React (TypeScript + Vite) frontend.

Every chat turn streams through langstage-core's `SessionAdapter`, which runs the graph via the in-process AG-UI adapter and relays its frames to the browser over SSE. The frontend is pre-built and bundled into the Python package as static files. No Node.js required at runtime.

## REST API

Because the backend is FastAPI, LangStage serves a **complete, always-in-sync OpenAPI
schema** for the whole REST surface (chat, files, canvas, cron, tasks, health) — use it as
the canonical reference for a programmatic client instead of reverse-engineering shapes:

| Route | What |
|---|---|
| `/docs` | Interactive **Swagger UI** — try every endpoint, see exact request/response schemas |
| `/redoc` | **ReDoc** — a clean, readable reference of the same schema |
| `/openapi.json` | The raw OpenAPI document — feed it to a client generator (`openapi-generator`, etc.) |

All three honor auth: with `--auth-password` set they return `401` without credentials
(like every route except `/api/health`). A couple of shapes worth knowing (and that `/docs`
spells out): `POST /api/files/upload` takes `path` as a **query** parameter (not a form
field), and `path` is the **full destination path** — `upload?path=P` stores the file at
`P`, so it round-trips with `read`/`download`/`delete?path=P` (end `path` with `/`, or point
it at an existing directory, to drop the upload inside under its own filename instead);
`/api/stream` is the SSE event stream keyed by `session_id`. One connection reads a session
at a time: a second one gets `409`, because two readers would split a turn's frames
between them. Pass `client=<an id of yours>` to name the reader; a connection with the
`client` of the current reader replaces it (your own reconnect), and a connection that is
replaced gets a last `superseded` frame. `POST /api/chat/complete` with the `session_id`
of a session that has an open stream is `409` for the same reason. A session with no open stream
and no running turn is dropped 60 seconds after its stream closes; reconnecting with the
same `session_id` picks the conversation back up from the checkpointer.
`GET /api/conversations` lists the session ids that have a conversation behind them (see
[History](#history)).

## Development

```bash
# Backend
pip install -e ".[dev]"
pytest tests/

# Frontend
cd frontend
npm install
npm run build    # outputs to langstage/static/
npm run dev      # dev server with hot reload (proxy to backend on :8050)
```

## Every stage for your LangGraph agent

langstage is the web stage (and namesake) of the **LangStage family**: write your agent once — any LangGraph `CompiledGraph`, from a single ReAct agent to a multi-agent supervisor — and run it on every stage with the same spec string (`module:attr` or `path/to/file.py:attr`), the same `langstage.toml` config file, and the same `LANGSTAGE_*` environment variables.

<p align="center">
  <a href="https://dkedar7.github.io/langstage-docs/"><img src="https://dkedar.com/media/langstage/langstage-cube.gif" alt="Animated overview: you define one LangGraph agent, and six LangStage faces assemble into a cube around it: a web app, a terminal, a notebook, an editor, an agent that learns, and your own app" width="800" /></a>
</p>

> **Multi-agent works out of the box.** A supervisor, swarm, or crew compiles to the same `CompiledStateGraph` langstage loads, so its routing and hand-offs stream just like a single agent — no extra setup. See [Running a multi-agent supervisor](https://dkedar7.github.io/langstage-docs/guides/multi-agent-supervisor/).

| Stage | Package | Try it |
|---|---|---|
| Web app | langstage | **you are here** |
| JupyterLab | [langstage-jupyter](https://github.com/dkedar7/langstage-jupyter) | `pip install langstage-jupyter`, then the chat sidebar in `jupyter lab` |
| Terminal | [langstage-cli](https://github.com/dkedar7/langstage-cli) | `langstage-cli -a my_agent.py:graph` |
| VS Code | [langstage-vscode](https://github.com/dkedar7/langstage-vscode) | install **LangStage** from the Marketplace or Open VSX: a standalone chat panel that also runs in Cursor and VSCodium |
| Reference agent | [langstage-hermes](https://github.com/dkedar7/langstage-hermes) | `LANGSTAGE_AGENT_SPEC=langstage_hermes.agent:graph` on any stage |
| Shared core | [langstage-core](https://github.com/dkedar7/langstage-core) | AG-UI streaming bridge + config resolver behind every stage |

### Serve over AG-UI

This surface's agent — any LangGraph `CompiledGraph` — can also be served over the [AG-UI protocol](https://github.com/dkedar7/langstage-core) for use with AG-UI compatible clients:

```bash
pip install "langstage-core[agui]"
langstage-agui --agent my_agent.py:graph
```

Renamed from **cowork-dash**: the old package name now just installs this one, and the `cowork-dash` command still works.

## License

MIT
