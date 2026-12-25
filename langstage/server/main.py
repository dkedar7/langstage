"""FastAPI application factory."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, Response

from langstage_core.tasks import TaskRunner, set_runner

from langstage.config import AppConfig
from langstage.conversations import Conversations
from langstage.server.middleware import add_middleware
from langstage.server.models import HealthResponse
from langstage.server.routes_config import create_config_router
from langstage.server.routes_files import create_files_router
from langstage.server.routes_canvas import create_canvas_router
from langstage.server.routes_session import create_session_router
from langstage.server.routes_chat import create_chat_router
from langstage.server.routes_conversations import create_conversations_router
from langstage.server.stream_consumers import StreamConsumers
from langstage.server.routes_cron import create_cron_router
from langstage.server.routes_tasks import create_tasks_router
from langstage.server.usage import UsageSessionAdapter
from langstage.scheduler import CronScheduler, set_scheduler
from langstage.tasks import SqliteCronStore, SqliteTaskStore
from langstage.workspace.file_manager import FileManager

#: Where the lifespan keeps the durable checkpointer it swaps in for the in-memory
#: one LangStage attached, relative to the workspace. `check` reports it (gh #183).
CHECKPOINT_DB = Path(".langstage") / "checkpoints.db"
from langstage.workspace.canvas_manager import CanvasManager


def _app_version() -> str:
    """The installed ``langstage`` version, for the health payload (gh #67)."""
    try:
        from langstage import __version__

        return __version__
    except Exception:  # noqa: BLE001 - never let the health probe fail on this
        return "0.0.0+unknown"


def _static_dir() -> Path:
    """Directory holding the pre-built React SPA (``langstage/static``).

    Populated at packaging time by the ``hatch_build.py`` build hook (gh #94), so a
    wheel installed from PyPI serves the real UI. A single source of truth for the
    path — also the seam the packaging/serving tests patch (see
    ``tests/test_frontend_packaging.py``)."""
    return Path(__file__).parent.parent / "static"


def frontend_bundled() -> bool:
    """Is the built SPA actually present in this install?

    The one predicate behind every place the missing-frontend condition surfaces —
    the serving branch below, the startup warning in ``app.py``, the ``/api/health``
    readiness payload, and ``langstage check`` (gh #96). They previously could not
    all agree because only the serving branch tested for it, so a frontend-less
    wheel served a JSON placeholder while the terminal, the health probe, and the
    doctor all reported a clean bill of health (gh #94).

    Routed through :func:`_static_dir` so the existing test seam keeps working.
    """
    static_dir = _static_dir()
    return static_dir.exists() and (static_dir / "index.html").exists()


def default_extractors(extra=None) -> list:
    """The web chat's extractors: the built-ins it renders, then ``extra`` (gh #260).

    ``DisplayInlineExtractor`` matches by shape too, so a tool of any name that returns
    the ``display_type`` / ``data`` shape renders inline, not only ``display_inline``.
    """
    from langstage_core.agui import _normalize_extractors
    from langstage_core.extractors.builtins import (
        DisplayInlineExtractor,
        ThinkToolExtractor,
        TodoExtractor,
    )

    return [ThinkToolExtractor(), TodoExtractor(), DisplayInlineExtractor(),
            *_normalize_extractors(extra)]


def create_fastapi_app(
    agent,
    workspace: Path,
    config: AppConfig,
    stream_parser_config: dict | None = None,
    icon_local_path: str | None = None,
    custom_css_content: str | None = None,
) -> FastAPI:
    """Create a FastAPI app with SSE streaming, REST, and static file serving."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await task_store.setup()
        # Upgrade an auto-attached in-memory checkpointer to a durable SQLite
        # one so conversation/interrupt state + the task review gate survive a
        # restart (and orphaned tasks resume from their last checkpoint). Only
        # touches checkpointers LangStage attached (the sentinel) — never a
        # user-supplied one.
        if getattr(agent, "_langstage_auto_checkpointer", False) is True:
            try:
                from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

                ckpt_db = workspace / CHECKPOINT_DB
                ckpt_db.parent.mkdir(parents=True, exist_ok=True)
                ckpt_cm = AsyncSqliteSaver.from_conn_string(str(ckpt_db))
                saver = await ckpt_cm.__aenter__()
                await saver.setup()
                app.state._ckpt_prior = agent.checkpointer
                agent.checkpointer = saver
                app.state._ckpt_cm = ckpt_cm
                # History reads the database through its own connection, so its
                # one-time scan never holds the lock turns write under (gh #232).
                conversations.scan_reader = lambda: AsyncSqliteSaver.from_conn_string(str(ckpt_db))
            except Exception:  # noqa: BLE001 - keep the in-memory saver on failure
                import logging
                logging.getLogger(__name__).warning(
                    "Durable checkpointer unavailable; keeping in-memory.",
                    exc_info=True,
                )
        await runner.start()
        scheduler.start()
        # Index past conversations in the background, now that the checkpointer the
        # server will use is in place (gh #232).
        conversations.start()

        try:
            yield
        finally:
            # Mirrors the old @app.on_event("shutdown") semantics: these run
            # unconditionally on shutdown, not just on a clean exit.
            await conversations.stop()  # before the checkpointer it reads is closed
            conversations.scan_reader = None
            scheduler.shutdown()
            await runner.shutdown()
            await task_store.close()
            ckpt_cm = getattr(app.state, "_ckpt_cm", None)
            if ckpt_cm is not None:
                # Put the in-memory saver back before closing the SQLite one, so the
                # graph object isn't left holding a closed connection ("no active
                # connection") when it outlives this server: a notebook that stops a
                # BackgroundServer and reuses the graph, or a module-cached graph
                # served again in the same process.
                agent.checkpointer = app.state._ckpt_prior
                try:
                    await ckpt_cm.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
            set_scheduler(None)
            set_runner(None)

    # Real package version (not a hardcoded "2.0.0") so the built-in OpenAPI schema
    # (/openapi.json, /docs, /redoc) reports the version users actually run (gh #71).
    app = FastAPI(
        title=f"{config.title} REST API",
        version=_app_version(),
        description=(
            "The LangStage web-stage REST API — chat (SSE), files, canvas, cron, and the "
            "task board. Interactive docs at /docs and /redoc; schema at /openapi.json. "
            "All endpoints require Basic Auth when --auth-password is set, except /api/health."
        ),
        lifespan=lifespan,
    )

    # Middleware
    add_middleware(
        app,
        debug=config.debug,
        auth_username=config.auth_username,
        auth_password=config.auth_password,
        cors_origins=config.cors_origins,
        bind_host=config.host,
        allowed_hosts=config.allowed_hosts,
    )

    # Shared services
    file_manager = FileManager(workspace)
    canvas_manager = CanvasManager(workspace)

    # One session-scoped streaming adapter owns agent execution + the SSE pipe.
    # Since core 1.0 (ADR 0003) it streams every turn through the in-process AG-UI
    # adapter — the only path — emitting the same SSE frames, so the frontend is
    # unchanged. max_result_len is large so the UI shows full tool output. Each turn
    # ends with a `usage` frame for the StatusBar token counter (gh #223).
    # The chat renders reflection, todos and rich inline content from `extraction`
    # frames, and core emits those only for registered extractors, so register the
    # built-in ones; an app's own extractors are added after them and win on a shared
    # tool name (gh #260).
    parser_config = dict(stream_parser_config or {})
    extractors = default_extractors(parser_config.pop("extractors", None))
    adapter = UsageSessionAdapter(
        graph=agent,
        max_result_len=50_000,
        extractors=extractors,
        **parser_config,
    )

    # REST API routes (mounted first — take precedence over static)
    app.include_router(create_config_router(config))
    app.include_router(create_files_router(file_manager))
    app.include_router(create_canvas_router(canvas_manager))
    app.include_router(create_session_router(adapter))
    # One reader per session's event stream (gh #236), shared by the stream route and
    # History's "Continue here".
    consumers = StreamConsumers()
    app.include_router(create_chat_router(adapter, file_manager=file_manager, consumers=consumers))

    # Past conversations, read from the agent's checkpointer (gh #232). The adapter
    # reports each turn so the list re-reads only the thread that changed. It runs the
    # stream's extractors too, so a reopened chat keeps its rich content (gh #265).
    conversations = Conversations(
        agent, adapter, max_result_len=50_000, consumers=consumers, extractors=extractors
    )
    adapter.turn_listener = conversations.touch
    app.include_router(create_conversations_router(conversations))

    # Durable task board: a SQLite-backed store + the shared TaskRunner worker
    # pool. The runner owns async task execution (queued → ongoing → done);
    # registered process-globally so agent tools can reach it later.
    task_db = workspace / ".langstage" / "tasks.db"
    task_db.parent.mkdir(parents=True, exist_ok=True)
    task_store = SqliteTaskStore(task_db)
    # Resolved through the unified config chain (defaults < langstage.toml < env <
    # overrides), so it appears in --show-config and a malformed value is caught by
    # the resolver — not a raw os.getenv here that dumped an unhandled ValueError
    # traceback at startup where a bad --port is reported cleanly. (gh #102)
    runner = TaskRunner(adapter, task_store, concurrency=config.task_concurrency)
    set_runner(runner)
    app.include_router(create_tasks_router(runner, task_store))

    # Cron schedules — a *producer* that enqueues onto the runner. Persisted in the
    # same tasks.db as the board (cron_jobs table) and reloaded here, so schedules
    # survive a restart like the board does (gh #151). Registered process-globally
    # so the agent's schedule_run tool can reach it.
    scheduler = CronScheduler(runner, store=SqliteCronStore(task_db))
    set_scheduler(scheduler)
    app.include_router(create_cron_router(scheduler))

    # Dedicated health/readiness endpoint under /api/* (so it never collides with the
    # SPA catch-all) and exempt from Basic Auth in the middleware, so a reverse proxy /
    # k8s / uptime probe always has an endpoint — even with auth on (gh #67).
    @app.get("/api/health", response_model=HealthResponse, response_model_exclude_unset=True)
    async def health(ready: int = 0) -> Response:
        """Liveness (default) or readiness (`?ready=1`).

        Liveness just proves the process is up. Readiness reflects real backend state:
        200 only if the agent object loaded AND the task store is reachable, else 503 —
        fixing the false-positive where the always-served SPA shell made ``/health``
        report healthy regardless of backend state.
        """
        payload = {"status": "ok", "version": _app_version()}
        if not ready:
            return JSONResponse(payload)

        # "loaded" (`is not None`) is vacuous — a failed load aborts startup, so a
        # serving process always has a non-None agent. And "loaded" ≠ "runnable": an
        # uncompiled StateGraph (the common BYO slip) loads fine but dies every turn
        # with no `astream`. Gate readiness on runnability — the exact check
        # `langstage check` uses (gh #39) — so a probe can't mark an unrunnable server
        # Ready (gh #69).
        agent_runnable = callable(getattr(agent, "astream", None))
        checks = {"agent": "ok" if agent_runnable else "not_runnable"}
        try:
            # A bounded query (filtered to a sentinel parent → empty) that still
            # exercises the DB connection, without loading the whole task table.
            await task_store.list(parent_id="__health_probe__")
            checks["task_store"] = "ok"
        except Exception as exc:  # noqa: BLE001 - any failure means not ready
            checks["task_store"] = f"unreachable: {type(exc).__name__}"

        # Readiness gate is computed BEFORE the frontend check is added, deliberately.
        # A missing SPA makes the web UI unavailable but leaves the REST/WS surface
        # fully functional, and a backend-only install is a supported configuration
        # (the packaging hook honours LANGSTAGE_SKIP_FRONTEND_BUILD=1). Failing
        # readiness on it would mark those deployments permanently un-Ready and pull
        # a working API out of a load balancer. So it is *reported*, not *gating* —
        # a monitor that cares can assert on `checks.frontend` explicitly. (gh #96)
        ok = all(v == "ok" for v in checks.values())
        checks["frontend"] = "ok" if frontend_bundled() else "missing"
        return JSONResponse(
            {"status": "ok" if ok else "degraded", "version": _app_version(), "checks": checks},
            status_code=200 if ok else 503,
        )

    # Expose for testing
    app.state.session_adapter = adapter
    app.state.stream_consumers = consumers
    app.state.conversations = conversations
    app.state.scheduler = scheduler
    app.state.task_runner = runner
    app.state.task_store = task_store

    # Serve custom CSS (always registered, so it never falls through to the SPA
    # catch-all). Stylesheet, not JSON — declare the real media type rather than
    # letting the schema advertise an empty application/json body (gh #98).
    # No custom CSS is the normal case, not an error: the frontend fetches this on
    # every load, and a 404 put a red console error on every page (gh #193). 204
    # tells it there's nothing to apply.
    @app.get(
        "/api/custom-css",
        response_class=Response,
        responses={200: {"content": {"text/css": {}}}, 204: {"description": "No custom CSS configured"}},
    )
    async def get_custom_css():
        if not custom_css_content:
            return Response(status_code=204)
        return Response(content=custom_css_content, media_type="text/css")

    # Serve local icon file if configured
    if icon_local_path:
        @app.get("/api/icon")
        async def get_icon():
            return FileResponse(icon_local_path)

    # Static file serving (pre-built React app)
    static_dir = _static_dir()
    if frontend_bundled():
        # Serve static assets
        assets_dir = static_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        # Favicon
        favicon = static_dir / "favicon.ico"
        if favicon.exists():
            @app.get("/favicon.ico")
            async def get_favicon():
                return FileResponse(str(favicon))

        # Catch-all: serve index.html for client-side routing. But NOT for the
        # API/WS namespaces — an unknown /api/* path must be a JSON 404, not a
        # 200 + the SPA HTML shell (which silently breaks programmatic clients
        # doing content-negotiation / error handling) (gh #-dogfood).
        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path == "api" or full_path.startswith(("api/", "ws/")):
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(str(static_dir / "index.html"))
    else:
        # No pre-built frontend — serve a placeholder
        @app.get("/")
        async def placeholder():
            return {
                "message": "LangStage backend is running.",
                "sse": "/api/stream?session_id=...",
                "api": {
                    "config": "/api/config",
                    "chat": "/api/chat",
                    "files": "/api/files/tree",
                    "canvas": "/api/canvas/items",
                },
                "note": "Build the frontend with: cd frontend && npm run build",
            }

    return app
