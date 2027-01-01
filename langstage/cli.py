"""CLI: langstage run [OPTIONS]."""

import os
import sys

import click
from langstage_core.console import console_safe, safe_print

from langstage.agent_tools import agent_tool_names as _agent_tool_names
from langstage.app import CoworkApp
from langstage.config import AppConfig
from langstage.server.lock import WorkspaceInUseError

# The keyless echo agent shipped with the shared core - see `--demo`.
DEMO_AGENT_SPEC = "langstage_core.demo.stub:graph"

# The LangStage family exit codes (langstage-core ADR 0007,
# https://github.com/dkedar7/langstage-core/blob/main/docs/adr/0007-family-exit-codes.md).
# Defined here rather than imported from langstage_core.cli so this release doesn't
# need a newer core; the numbers are the contract.
EXIT_OK = 0      # success
EXIT_FAIL = 1    # not configured, load error, turn error, check failed, can't start
EXIT_PAUSED = 2  # the turn paused on a human-in-the-loop interrupt
EXIT_USAGE = 64  # bad or conflicting arguments (click's own default is 2 == "paused")


class _Group(click.Group):
    """click group whose usage errors exit 64, not click's 2.

    click raises ``UsageError`` (and its ``BadParameter`` / ``NoSuchOption`` subclasses)
    from argument parsing, from ``resolve_command`` for an unknown subcommand, and from
    our own command bodies; all of them pass through ``make_context`` or ``invoke`` here.
    Setting ``exit_code`` on the instance keeps click's message and formatting.
    """

    def make_context(self, *args, **kwargs):
        try:
            return super().make_context(*args, **kwargs)
        except click.UsageError as e:
            e.exit_code = EXIT_USAGE
            raise

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except click.UsageError as e:
            e.exit_code = EXIT_USAGE
            raise


def _port_bind_error(host, port):
    """Return a one-line reason ``host:port`` can't be served, or None if it's free.

    Probed before the server banner so a busy port is a clean one-line error and exit 1
    rather than a success banner followed by uvicorn's own exit 3 (ADR 0007).

    The probe binds the way uvicorn will (gh #225): ``SO_REUSEADDR`` on POSIX, so the
    previous run's socket in ``TIME_WAIT`` doesn't read as busy for a minute after a
    restart, while a live listener still fails with ``EADDRINUSE``. On Windows the option
    would let a second server share a port that is really in use, so it stays off there,
    as in uvicorn and ``langstage_core.agui``.

    It also probes *every* address the host resolves to, as asyncio's ``create_server``
    (which uvicorn uses) binds them all (gh #247). ``localhost`` resolves to ``::1`` and
    ``127.0.0.1``; probing only the first let a server holding ``127.0.0.1`` pass the
    probe, and uvicorn then failed after printing the banner. IPv6 sockets set
    ``IPV6_V6ONLY`` as asyncio does, so ``::`` and ``0.0.0.0`` are probed separately."""
    import socket

    try:
        infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, 0,
                                   socket.AI_PASSIVE)
    except OSError as exc:
        return f"cannot serve at http://{host}:{port}: {exc.strerror or exc}"
    seen = set()
    for family, type_, proto, _, addr in infos:
        if (family, addr[:2]) in seen:
            continue
        seen.add((family, addr[:2]))
        try:
            sock = socket.socket(family, type_, proto)
        except OSError:
            continue  # this family isn't available here; asyncio skips it too
        try:
            with sock:
                if sys.platform != "win32":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == getattr(socket, "AF_INET6", None) and hasattr(socket, "IPV6_V6ONLY"):
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind(addr)
        except OSError as exc:
            if _is_addr_in_use(exc):
                return (f"port {port} is already in use on {addr[0]}; "
                        "pass --port or set LANGSTAGE_PORT")
            return f"cannot serve at http://{host}:{port}: {exc.strerror or exc}"
    return None


def _is_addr_in_use(exc: OSError) -> bool:
    """``EADDRINUSE`` on POSIX; ``WSAEADDRINUSE`` (10048) on Windows."""
    import errno

    return exc.errno in (errno.EADDRINUSE, 10048) or getattr(exc, "winerror", None) == 10048


def _echo(message: str) -> None:
    """``click.echo`` that can't crash on a non-UTF-8 console.

    On a cp1252 console (the Windows default for a Western locale) an emoji / CJK
    character in a config value, an agent reply or a spec path raised
    ``UnicodeEncodeError`` from ``click.echo`` (gh #115, #146). The text goes through
    ``langstage_core.console.console_safe`` first, which backslash-escapes only what the
    stream can't encode, the same rule ``safe_print`` uses. It still goes out through
    ``click.echo`` so the ``check`` lines keep click's strip-colors-when-piped
    behavior. Plain output uses ``safe_print`` directly.
    """
    click.echo(console_safe(message, sys.stdout))


@click.group(cls=_Group, invoke_without_command=True,
             epilog="Exit codes: 0 ok, 1 failed (no/bad agent, turn error, check failed, "
                    "can't start), 2 paused on a human-in-the-loop interrupt, 64 usage error.")
@click.version_option(package_name="langstage", prog_name="langstage")
@click.option(
    "--show-config",
    is_flag=True,
    help="Print the resolved configuration (defaults < langstage.toml < env < CLI) and exit.",
)
@click.pass_context
def main(ctx, show_config):
    """LangStage - every stage for your LangGraph agent (web)."""
    if show_config:
        # safe_print: a config value (an emoji in the welcome message) must not crash
        # the diagnostic on a cp1252 console (gh #146).
        safe_print(AppConfig.resolve().describe())
        ctx.exit(0)
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@main.command()
@click.option("--agent", "-a", "agent_spec", default=None, help="Agent spec (e.g., my_agent.py:agent)")
@click.option("--demo", is_flag=True, default=False, help="Run with the built-in keyless demo agent - no API key needed")
@click.option("--workspace", default=None, type=click.Path(), help="Workspace directory")
# click.IntRange gives an explicit --port the clean hard error the interactive flag
# deserves ("Invalid value for '--port': 70000 is not in the range 1<=x<=65535"), at
# parse time before the server starts — mirroring how --theme hard-rejects. The ambient
# paths (env / langstage.toml / Python override) instead DEGRADE to the default + a note
# via langstage-core's resolver validator (>=1.0.33). Either way the out-of-range value
# is never silently masked to 16 bits by uvicorn and mis-bound (gh #123).
@click.option("--port", default=None, type=click.IntRange(1, 65535), help="Server port (default: 8050)")
@click.option("--host", default=None, help="Server host (default: localhost)")
@click.option("--debug", is_flag=True, default=None, help="Enable debug mode")
@click.option("--title", default=None, help="App title in header bar")
@click.option("--subtitle", default=None, help="Subtitle below title")
@click.option("--welcome-message", default=None, help="Chat welcome message (Markdown)")
@click.option("--theme", default=None, type=click.Choice(["light", "dark", "auto"]), help="UI theme")
@click.option("--agent-name", default=None, help="Display name for the agent (default: agent's .name)")
@click.option("--icon-url", default=None, help="URL to a custom icon image for the header and welcome screen")
@click.option("--auth-username", default=None, help="Basic auth username (default: admin)")
@click.option("--auth-password", default=None, help="Basic auth password (enables auth when set)")
@click.option("--save-workflow-prompt", default=None, help="Custom prompt template for /save-workflow command")
@click.option("--run-workflow-prompt", default=None, help="Custom prompt template for /run-workflow command (use {filename} placeholder)")
@click.option("--create-workflow-prompt", default=None, help="Custom prompt template for /create-workflow command")
@click.option("--custom-css", default=None, type=click.Path(exists=True), help="Path to custom CSS file for theming")
@click.option("--show-canvas/--no-show-canvas", "show_canvas", default=None, help="Force-show or force-hide the Canvas tab (default: auto-detect from CanvasMiddleware)")
@click.option("--show-files/--no-show-files", "show_files", default=None, help="Show or hide the Files tab (default: shown)")
@click.option("--no-browser", is_flag=True, default=False, help="Don't auto-open browser")
def run(agent_spec, demo, workspace, port, host, debug, title, subtitle, welcome_message, theme, agent_name, icon_url, auth_username, auth_password, save_workflow_prompt, run_workflow_prompt, create_workflow_prompt, custom_css, show_canvas, show_files, no_browser):
    """Start the LangStage server."""
    if demo:
        if agent_spec:
            raise click.UsageError("--demo and --agent are mutually exclusive.")
        agent_spec = DEMO_AGENT_SPEC
    _note_unknown_toml_keys(AppConfig.resolve())  # gh #249
    try:
        app = CoworkApp(
            agent_spec=agent_spec,
            workspace=workspace,
            port=port,
            host=host,
            debug=debug if debug else None,
            title=title,
            subtitle=subtitle,
            welcome_message=welcome_message,
            theme=theme,
            agent_name=agent_name,
            icon_url=icon_url,
            auth_username=auth_username,
            auth_password=auth_password,
            save_workflow_prompt=save_workflow_prompt,
            run_workflow_prompt=run_workflow_prompt,
            create_workflow_prompt=create_workflow_prompt,
            custom_css=custom_css,
            show_canvas=show_canvas,
            show_files=show_files,
        )
    except (RuntimeError, ValueError, FileNotFoundError, AttributeError, ImportError) as e:
        # Two distinct failure classes, both surfaced as a clean one-line CLI error
        # instead of a raw traceback:
        #  - RuntimeError: building the built-in default agent needs the `deepagents`
        #    extra + an LLM key; on a clean `pip install langstage` it isn't there.
        #    (gh #46)
        #  - ValueError / FileNotFoundError / AttributeError / ImportError: the common
        #    `--agent` typos — malformed spec, a path that doesn't exist, a missing
        #    attribute, an unimportable module — all raised by the shared loader. This
        #    mirrors how the sibling `check` command reports the identical failures as
        #    `[fail] failed to load: …` rather than dumping a traceback. (gh #90)
        # Fall back to the exception class name when its message is empty — e.g. a
        # module that raises `NotImplementedError()` (`str(e) == ""`), which would
        # otherwise surface as a bare `Error: ` with nothing after the colon. This
        # keeps `run` in sync with `check`'s identical fallback. (gh #92)
        raise click.ClickException(str(e) or type(e).__name__) from e
    # A busy port is "can't start": exit 1 with one clean line, before the banner.
    cfg = getattr(app, "config", None)  # absent only on test doubles
    reason = _port_bind_error(cfg.host, cfg.port) if cfg is not None else None
    if reason:
        raise click.ClickException(reason)
    try:
        app.run(open_browser=not no_browser)
    except WorkspaceInUseError as e:
        raise click.ClickException(str(e)) from e
    except KeyboardInterrupt:
        # uvicorn raises the Ctrl+C again after a clean shutdown; click would turn it into
        # "Aborted!" and exit 1, which means "couldn't start".
        return
    except SystemExit as e:
        # uvicorn exits 3 (STARTUP_FAILURE) when startup fails after the probe (a race
        # on the port, a lifespan error). Map any non-zero code to the family's 1.
        if e.code not in (None, 0):
            raise SystemExit(EXIT_FAIL) from e
        raise


@main.command()
@click.option("--workspace", default=None, type=click.Path(), help="Workspace directory")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Emit the resolved config as JSON (each field's value, source and env / "
                   "TOML key; the TOML files read or found malformed; and `issues`) so a "
                   "deploy step can assert what a container resolved.")
@click.option("--strict", is_flag=True, default=False,
              help="Exit non-zero (1) when the config isn't clean: a malformed langstage.toml, "
                   "a value that was degraded to its default because it was malformed or "
                   "invalid (bad port, invalid theme, non-bool show_files, ...), or an "
                   "unknown/typo'd langstage.toml key. The JSON lists each one under "
                   "`issues`. Lets a CI/deploy step gate on the exit code alone. Default (no "
                   "--strict) always exits 0. Composes with --json (same output, same "
                   "exit-code contract).")
@click.pass_context
def config(ctx, workspace, as_json, strict):
    """Show the resolved configuration: each value, its source, and the
    env var / langstage.toml key that sets it.

    Add ``--strict`` to make it a CI gate: exit non-zero if anything had to be ignored
    or degraded (a malformed langstage.toml, a malformed or invalid value, an unknown
    key), each of which otherwise ships a running-but-wrong server silently.
    (gh #125, #138)"""
    overrides = {"workspace_root": workspace} if workspace else None
    cfg = AppConfig.resolve(overrides=overrides)
    # Everything this resolve ignored or degraded, as data (langstage-core >= 1.0.36,
    # plus langstage's own theme enum; see AppConfig.config_issues). --strict fails on
    # it, and --json carries it as `issues` (gh #138).
    issues = cfg.config_issues()

    if not as_json:
        # describe() names a present-but-malformed langstage.toml as MALFORMED rather
        # than "not found" (core >= 1.0.36, gh #170). safe_print so a config value with
        # an emoji can't crash this on a cp1252 console (gh #146).
        safe_print(cfg.describe())
    else:
        import json as _json

        # core's config_dict() is the family-wide machine-readable shape (value, source,
        # env / TOML key per field; toml.found / paths / malformed / malformed_files;
        # issues), so the JSON can't drift from describe() (gh #170). The two
        # pre-1.0.36 top-level keys stay for existing consumers (gh #120).
        payload = cfg.config_dict()
        payload["toml_read_from"] = payload["toml"]["paths"]
        payload["unknown_toml_keys"] = payload["toml"]["unknown_keys"]
        # Config values are scalars or Paths: default=str stringifies the Paths.
        safe_print(_json.dumps(payload, indent=2, default=str))

    if strict and issues:
        n = len(issues)
        # One stderr line per issue, so it survives a `... --json | jq` pipe on stdout,
        # then a non-zero exit so CI fails the build.
        safe_print(f"error: config is not clean: {n} issue{'s' if n != 1 else ''} (--strict)",
                   file=sys.stderr)
        for issue in issues:
            safe_print(f"  - {issue['message']}", file=sys.stderr)
        ctx.exit(1)


@main.command()
@click.option("--path", "target", default="langstage.toml", type=click.Path(),
              help="Target file or directory (default: ./langstage.toml).")
@click.option("--force", is_flag=True, default=False, help="Overwrite an existing file.")
def init(target, force):
    """Scaffold a commented langstage.toml (the inverse of `config`).

    Writes a starter config with every option present but commented out, grouped
    into its TOML section and annotated with its env-var equivalent - generated
    from the same metadata `config` reads, so the two never drift.
    """
    from pathlib import Path

    from langstage.config_template import render_langstage_toml

    dest = Path(target)
    # A directory target (existing dir, or a path ending in a separator) → drop
    # langstage.toml inside it; otherwise `target` is the file to write.
    if dest.is_dir() or str(target).endswith(("/", "\\")):
        dest = dest / "langstage.toml"
    if dest.exists() and not force:
        raise click.ClickException(f"{dest} already exists. Use --force to overwrite.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_langstage_toml(), encoding="utf-8")

    # Project config is found by walking UP from the cwd for a file named
    # langstage.toml, so a file written below the cwd (`--path cfg/`) or under another
    # name is never read. Say so instead of pointing at a `langstage config` that
    # would report "no langstage.toml found" (gh #142).
    from langstage_core.host.config import PROJECT_TOML, _find_project_toml

    found = _find_project_toml()
    if found is not None and found.resolve() == dest.resolve():
        safe_print(f"Wrote {dest}  -  edit it, then `langstage config` to verify.")
        return
    if dest.name != PROJECT_TOML:
        why = (f"only a file named {PROJECT_TOML} is discovered, so rename it to "
               f"{PROJECT_TOML} in the directory you run langstage from (or one above it)")
    else:
        why = (f"langstage looks for {PROJECT_TOML} in the current directory and its "
               f"parents, so run langstage from {dest.parent} (or a directory below it)")
    shadow = f" (the nearer {found} wins from here)" if found is not None else ""
    safe_print(f"Wrote {dest}.\n"
               f"note: it is not discovered from the current directory{shadow}: {why}. "
               f"Check with `langstage config`, which lists the file it reads.")


def _is_agent_key(key: str) -> bool:
    """Whether an unknown TOML key was probably meant to name the agent: anything under
    ``[agent]`` / ``[agents]``, or a ``spec`` / ``agent_spec`` key anywhere (gh #249)."""
    parts = key.split(".")
    return parts[0] in ("agent", "agents") or parts[-1] in ("spec", "agent_spec")


def _toml_file_for(cfg, key: str):
    """The langstage.toml that holds ``key`` (the nearest file wins), cwd-relative when
    it sits below the cwd. ``None`` when core doesn't expose per-file data."""
    from pathlib import Path

    for path, data in reversed(getattr(cfg, "_toml_files", None) or []):
        node = data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        if node is not None:
            try:
                rel = Path(path).resolve().relative_to(Path.cwd().resolve())
                return f"./{rel.as_posix()}"
            except (ValueError, OSError):
                return str(path)
    return None


def _note_unknown_toml_keys(cfg) -> list[str]:
    """Print one stderr note per unknown ``langstage.toml`` key; return every such key.

    ``config`` lists them, but ``run`` / ``check`` / ``chat`` didn't, so a typo'd or
    misplaced ``[agent] spce`` / ``[agents]`` / top-level ``spec`` was silently
    ignored and the run fell back to the built-in default agent, with an error about
    the ``deepagents`` extra that pointed at the wrong fix (gh #249). Same style as the
    invalid-value note. A misplaced bare key (``debug`` under ``[server]``) is skipped:
    core already notes it at resolve time. A diagnostic must never break the command.
    """
    try:
        issues = [i for i in cfg.config_issues() if i.get("kind") == "unknown_toml_key"]
        misplaced = set(getattr(cfg, "_misplaced_bare_keys", dict)())
    except Exception:  # noqa: BLE001
        return []
    no_spec = not getattr(cfg, "agent_spec", None)
    keys = []
    for issue in issues:
        key = issue["key"]
        keys.append(key)
        if key in misplaced:
            continue
        agent_key = _is_agent_key(key) and no_spec
        hint = issue.get("did_you_mean") or ("agent.spec" if agent_key else None)
        where = _toml_file_for(cfg, key)
        msg = f"note: unknown key {key}{f' in {where}' if where else ''} ignored"
        if hint:
            msg += f" (did you mean {hint}?)"
        if agent_key:
            msg += '. The agent spec goes in the [agent] table: [agent] spec = "path/to/agent.py:graph"'
        safe_print(msg, file=sys.stderr)
    return keys


def _resolved_agent_spec():
    """The ``agent_spec`` that ``run`` would serve when no ``--agent`` is given.

    ``check`` and ``chat`` used to guard on the raw flag, so a spec configured through
    ``LANGSTAGE_AGENT_SPEC`` or ``langstage.toml`` (which ``config`` shows and ``run``
    honors) was ignored and they demanded ``--agent`` (gh #143). Returns the resolved
    config too, so a ``file.py:attr`` spec from a TOML file can be loaded relative to
    that file, as ``CoworkApp`` does.
    """
    cfg = AppConfig.resolve()
    return cfg.agent_spec, cfg


def _load_error_detail(e: BaseException) -> str:
    """Format a load-time exception as one actionable line, prefixed with its class.

    Falls back to the bare class name when ``str(e)`` is empty — e.g.
    ``NotImplementedError()``, which any model that doesn't support tool-calling
    raises from ``bind_tools()`` inside ``create_react_agent(...)``. Without the
    fallback the human `check` line and the `--json` error would end in a bare
    `: ` with nothing after it. Shared by both so they can't drift. (gh #92)
    """
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


@main.command()
@click.option("--agent", "-a", "agent_spec", default=None, help="Agent spec to check (e.g., my_agent.py:agent). Default: what `run` serves: "
                   "the configured LANGSTAGE_AGENT_SPEC / langstage.toml [agent] spec, else "
                   "the built-in default agent.")
@click.option("--demo", is_flag=True, default=False, help="Check the built-in demo agent instead")
@click.option("--live", is_flag=True, default=False,
              help="Also run ONE real turn through the agent (needs a working "
                   "model/key) and fail if it errors — a true readiness gate, "
                   "beyond the static checks. Uses the shared langstage-core preflight.")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Emit the result as a stable JSON object (loads, agent_name, per-check "
                   "ok/detail, live) instead of human lines, preserving the exit-code "
                   "contract — so CI can gate on individual findings (e.g. "
                   "`... --json | jq -e '.loads and .checks.canvas.ok'`).")
def check(agent_spec, demo, live, as_json):
    """Preflight a bring-your-own agent: load it and report which LangStage
    features will light up (and which need a convention or tool to unlock).

    The static checks are fast and need no API key. Add ``--live`` to also run one
    real turn and fail if the agent errors — the same readiness a first chat would
    prove, so a runnable-but-broken agent (bad key, tool that fails at runtime)
    doesn't pass here and die at chat time.

    Add ``--json`` for a machine-readable object (same exit codes) so a pipeline can
    gate on any individual check, not just the coarse pass/fail."""
    import json as _json

    from langstage_core import load_agent_spec

    from langstage.middleware import agent_uses_canvas_middleware

    spec = DEMO_AGENT_SPEC if demo else agent_spec
    base_dir = None
    default_workspace = None
    # Unknown langstage.toml keys: one stderr note each, also under --json (gh #249).
    ignored_keys = _note_unknown_toml_keys(AppConfig.resolve())
    ignored_agent_keys: list[str] = []
    if not spec:
        # No flag: preflight what `run` would serve, i.e. the spec resolved from env /
        # langstage.toml (gh #143), or with nothing configured the built-in default
        # agent, built for the resolved workspace exactly as CoworkApp does (gh #187).
        spec, cfg = _resolved_agent_spec()
        ignored_agent_keys = [k for k in ignored_keys if _is_agent_key(k)]
        if spec:
            base_dir = cfg.toml_dir_for("agent_spec")
        else:
            default_workspace = cfg.workspace_root

    ok =click.style("[ ok ]", fg="green")
    warn = click.style("[warn]", fg="yellow")
    fail = click.style("[fail]", fg="red")

    # The structured result is built alongside the human lines so the two can't
    # diverge; `--json` prints it and suppresses the human output (gh #73).
    report = {
        "spec": spec,
        "default_agent": default_workspace is not None,
        "loads": False,
        "agent_name": None,
        "checks": {},
        "live": {"ran": False},
        "unknown_toml_keys": ignored_keys,
        "ok": False,
    }

    def say(msg):
        if not as_json:
            # cp1252-safe: the spec path, agent name and error detail are user text.
            _echo(msg)

    def finish(code):
        # Single exit point: stamp overall ok, emit JSON in --json mode, preserve the
        # exit-code contract (1 = load failure / not runnable / --live error; else 0).
        report["ok"] = code == 0
        if as_json:
            safe_print(_json.dumps(report, indent=2))
        raise SystemExit(code)

    if default_workspace is not None and ignored_agent_keys:
        # Something IS configured, under a key nothing reads (gh #249).
        say("Checking agent: the built-in default agent (no agent spec resolved: "
            f"langstage.toml's {', '.join(ignored_agent_keys)} was ignored, see the note "
            "above; this is what `run` serves)\n")
    elif default_workspace is not None:
        say("Checking agent: the built-in default agent (nothing is configured, so this "
            "is what `run` serves)\n")
    else:
        say(f"Checking agent: {spec}\n")
    try:
        if default_workspace is not None:
            # Needs the `deepagents` extra; without it this raises the same install hint
            # `run` shows, reported below as a load failure (gh #187).
            import contextlib

            from langstage.default_agent import create_default_agent

            quiet = contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext()
            with quiet:
                agent = create_default_agent(default_workspace)
        else:
            # Under --json, the agent's import-time prints (a library's load banner, a
            # debug print) go to stderr, so stdout stays the one JSON object the CI gate
            # parses (gh #140).
            agent = load_agent_spec(spec, base_dir=base_dir, stdout_to_stderr=as_json)
    except Exception as e:  # noqa: BLE001 - report load failure cleanly
        detail = _load_error_detail(e)  # falls back to the class name for a message-less exc (gh #92)
        report["error"] = detail
        say(f"{fail} failed to load: {detail}")
        finish(1)

    # Loading the object is not enough — the server drives the agent via
    # astream(), so a non-runnable object (an uncompiled StateGraph, a dict, an
    # int) starts fine and then dies mid-stream with "'X' object has no attribute
    # 'astream'". Preflight exists to catch exactly that, so gate the all-clear
    # on runnability instead of reporting `[ ok ] loads` for any object. (gh #39)
    if not callable(getattr(agent, "astream", None)):
        if callable(getattr(agent, "compile", None)):
            # The single most common BYO mistake: exported the builder, not the
            # compiled graph (forgot `.compile()`).
            detail = (f"not runnable: this is an uncompiled {type(agent).__name__} - "
                      "call .compile() and export the result")
        else:
            detail = (f"not runnable: loaded a {type(agent).__name__}, which is not a LangGraph "
                      "graph (no astream()). Export a compiled graph (module:attr or file.py:attr).")
        report["error"] = detail
        say(f"{fail} {detail}")
        finish(1)

    report["loads"] = True
    say(f"{ok} loads")
    # Report the name the UI will show: `run` discards a generic default like
    # "LangGraph" and keeps its own defaults, so `check` must not advertise it (gh #153).
    from langstage.app import meaningful_agent_name

    raw_name = getattr(agent, "name", None)
    name = meaningful_agent_name(agent)
    report["agent_name"] = name
    if name:
        say(f"{ok} agent name: {name}")
    elif raw_name:
        say(f"{warn} agent name: none (the graph's default name {raw_name!r} is ignored; "
            "the UI shows the defaults - set graph.name or --agent-name)")

    # Checkpointer - what `run` will actually serve with: the graph's own, else the
    # SQLite one the server swaps in for its auto-attached saver (gh #183).
    from langstage.app import served_checkpointer

    durable, ckpt_detail = served_checkpointer(agent)
    report["checks"]["checkpointer"] = {"ok": durable, "detail": ckpt_detail}
    say(f"{ok} checkpointer: {ckpt_detail}" if durable
        else f"{warn} checkpointer: {ckpt_detail} - supply a durable one to keep "
             "conversations and interrupts across restarts")

    # History - the past-conversations list reads the same checkpointer (gh #232).
    from langstage.app import served_history

    history_ok, history_detail = served_history(agent)
    report["checks"]["history"] = {"ok": history_ok, "detail": history_detail}
    say(f"{ok if history_ok else warn} history: {history_detail}")

    # Canvas
    has_canvas = agent_uses_canvas_middleware(agent)
    report["checks"]["canvas"] = {
        "ok": has_canvas,
        "detail": "CanvasMiddleware detected" if has_canvas else "no CanvasMiddleware",
    }
    say(f"{ok} CanvasMiddleware detected - Canvas tab will show" if has_canvas
        else f"{warn} no CanvasMiddleware - Canvas hidden (attach it to enable)")

    # Capability tools (best-effort introspection)
    tools = _agent_tool_names(agent)
    introspected = tools is not None
    if not introspected:
        say(f"{warn} could not introspect tools - the checks below are best-effort")
        tools = set()
    has_task = any(t.endswith(("async_task", "async_tasks")) for t in tools)
    has_cron = "schedule_run" in tools
    has_todos = "write_todos" in tools

    def _detail(present, absent_msg):
        if present:
            return "present"
        return absent_msg if introspected else f"{absent_msg} (tools not introspectable)"

    report["checks"]["write_todos"] = {"ok": has_todos, "detail": _detail(has_todos, "not found")}
    report["checks"]["async_tasks"] = {"ok": has_task, "detail": _detail(has_task, "not found")}
    report["checks"]["schedules"] = {"ok": has_cron, "detail": _detail(has_cron, "not found")}
    say(f"{ok if has_todos else warn} write_todos "
        + ("present - Plan tab will populate" if has_todos else "not found - Plan tab may stay empty"))
    say(f"{ok if has_task else warn} async task tools "
        + ("present - agent can self-delegate" if has_task
           else "not found - add `from langstage import LANGSTAGE_TOOLS` to your agent's tools"))
    say(f"{ok if has_cron else warn} schedule tools "
        + ("present - agent can create schedules" if has_cron else "not found (LANGSTAGE_TOOLS adds these too)"))

    # --live: the static checks above prove the agent is a runnable graph, not that
    # it can actually complete a turn (a bad key / a tool that fails at runtime / a
    # broken state schema all pass static and die at first chat). Run one real turn
    # through the shared langstage-core preflight and fail the check if it errors —
    # so a green `check --live` is a true readiness gate. (ADR 0004)
    if live:
        from langstage_core.agui import verify as _core_verify

        say("")
        result = _core_verify(agent)
        report["live"] = {"ran": True, "ok": bool(result.ok)}
        if result.ok:
            say(f"{ok} live turn: {result.reason}")
        else:
            report["live"]["error"] = result.reason
            say(f"{fail} live turn failed: {result.reason}")
            finish(1)

    # Everything above preflights the *agent*. This one preflights the *install*:
    # a wheel that shipped without the SPA serves a JSON placeholder at `/` and
    # gives no other signal, so a CI gate could pass a deploy whose entire UI is
    # missing. Reported as a warning, not a failure — the REST/WS API works fine
    # without it and a backend-only install is supported — so the exit-code
    # contract is unchanged. (gh #96)
    from langstage.server.main import frontend_bundled

    has_frontend = frontend_bundled()
    report["checks"]["frontend"] = {
        "ok": has_frontend,
        "detail": "bundled SPA present" if has_frontend
        else "bundled frontend missing - web UI unavailable (JSON placeholder only)",
    }
    say(f"{ok} bundled frontend present - web UI will serve" if has_frontend
        else f"{warn} bundled frontend missing - web UI unavailable "
             "(JSON placeholder only); reinstall or `cd frontend && npm run build`")

    say("\nAlways available from the UI regardless of the agent: chat, "
        "tool-call view, file browser, the task board (delegate), and schedules.")
    finish(0)


def _chat_payload(
    content, tool_calls, outcome, *, interrupt=None, error=None, interrupts=()
) -> dict:
    """The one ``chat --json`` object, the same keys on every path (complete, paused,
    errored, failed to load), so a pipeline reads ``.outcome`` / ``.interrupt`` /
    ``.error`` without checking which keys exist. ``outcome`` and ``interrupt`` match
    what ``POST /api/chat/complete`` returns for the same turn (gh #203). ``interrupts``
    lists every approval a paused turn waits on: several after parallel branches (gh #272)."""
    return {
        "content": content,
        "tool_calls": tool_calls,
        "outcome": outcome,
        "interrupt": interrupt,
        "interrupts": list(interrupts),
        "error": error,
    }


def _indented(text, prefix: str) -> str:
    """``text`` with ``prefix`` before each of its lines (a multi-line question too)."""
    return "\n".join(prefix + line for line in str(text).splitlines() or [""])


# What `_interrupt_lines` prints on its own, or that only the machinery reads.
_REQUEST_KEYS = frozenset({
    "description", "args", "tool_call_id", "interrupt_id", "allowed_decisions", "review_configs",
})


def _interrupt_lines(interrupt) -> list[str]:
    """What a paused turn is waiting for, as the lines human-mode ``chat`` prints:
    each action request (its name, description and arguments, or the bare text of an
    ``interrupt("...")``) and the decisions the interrupt allows (gh #203).

    A request names itself ``tool``, ``action`` (the HumanInterrupt / ``ask_user``
    shape) or ``name`` (LangChain's HITL middleware), the same keys the web chat's
    approval dialog reads. Any other value in the request is printed too: a graph's own
    ``interrupt({"question": ..., "amount": ...})`` names no action (gh #279).
    """
    import json as _json

    lines = ["Paused: the agent is waiting for a decision."]
    if not isinstance(interrupt, dict):
        return lines
    for request in interrupt.get("action_requests") or []:
        if not isinstance(request, dict):
            lines.append(_indented(request, "  "))
            continue
        # Only the key used as the heading is left out below: in {"action": "delete_customer",
        # "name": "Acme Corp"} the name is what is being approved (gh #283).
        heading = next((k for k in ("tool", "action", "name") if request.get(k)), None)
        label = request.get(heading) if heading else None
        # ...and a second key that only repeats it.
        hidden = _REQUEST_KEYS | {k for k in ("tool", "action", "name") if request.get(k) in (None, label)}
        if request.get("type") == "tool_call":  # LangChain's own marks, not the graph's
            hidden |= {"type", "id"}
        detail_prefix = "    " if label else "  "
        if label:
            lines.append(f"  {label}")
        if request.get("description"):
            lines.append(_indented(request["description"], detail_prefix))
        args = request.get("args")
        if isinstance(args, dict):
            for key, value in args.items():
                shown = value if isinstance(value, str) else _json.dumps(value, default=str)
                lines.append(_indented(f"{key}: {shown}", detail_prefix))
        elif args is not None:
            lines.append(_indented(_json.dumps(args, default=str), detail_prefix))
        for key, value in request.items():
            if key not in hidden and value is not None:
                shown = value if isinstance(value, str) else _json.dumps(value, default=str)
                lines.append(_indented(f"{key}: {shown}", detail_prefix))
    decisions = interrupt.get("allowed_decisions") or []
    if decisions:
        lines.append(f"Allowed decisions: {', '.join(str(d) for d in decisions)}")
    return lines


def _paused_lines(result) -> list[str]:
    """:func:`_interrupt_lines` for every approval the turn paused on (gh #272)."""
    approvals = result.interrupts or [result.interrupt]
    lines = [line for a in approvals for line in _interrupt_lines(a)[1:]]
    head = "Paused: the agent is waiting for "
    head += "a decision." if len(approvals) == 1 else f"{len(approvals)} decisions."
    return [head, *lines]


def _arg(value: str) -> str:
    """Quote a command-line argument only when it needs it (a path with spaces)."""
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


def _decide_hint_lines(agent_spec: str | None, demo: bool, workspace: str | None) -> list[str]:
    """How to answer a paused ``chat`` turn, printed after its interrupt (gh #205).

    ``chat`` can't resume: the paused thread lives in its one-shot process. So point at
    the two stages that can, naming the agent that ran so the line can be copied as-is:
    the web app's approval dialog and langstage-cli's terminal approval menu (a separate
    package, so it's phrased as optional). The built-in default agent has no spec
    langstage-cli could load, so then only ``langstage run`` is named.
    """
    if demo:
        run_cmd, cli_cmd = "langstage run --demo", "langstage-cli --demo"
    elif agent_spec:
        run_cmd = f"langstage run -a {_arg(agent_spec)}"
        cli_cmd = f"langstage-cli -a {_arg(agent_spec)}"
    else:
        run_cmd, cli_cmd = "langstage run", None
    if workspace:
        # langstage-cli has no --workspace; only `run` takes it.
        run_cmd += f" --workspace {_arg(str(workspace))}"
    width = max(len(run_cmd), len(cli_cmd or ""))
    lines = [
        "To answer it, run the prompt where you can decide:",
        f"  {run_cmd.ljust(width)}   (the web app's approval dialog)",
    ]
    if cli_cmd:
        lines.append(
            f"  {cli_cmd.ljust(width)}   (the terminal's approval menu, with langstage-cli installed)"
        )
    return lines


@main.command()
@click.option("--agent", "-a", "agent_spec", default=None,
              help="Agent spec (e.g., my_agent.py:agent). Default: the configured "
                   "LANGSTAGE_AGENT_SPEC / langstage.toml [agent] spec, as `run` uses.")
@click.option("--demo", is_flag=True, default=False, help="Run one turn against the built-in keyless demo agent - no API key needed")
@click.option("--workspace", default=None, type=click.Path(), help="Workspace directory")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Emit the turn as JSON ({content, tool_calls, outcome, interrupt, "
                   "error}) for scripting/CI, instead of just the assistant text.")
@click.option("--no-context", "no_context", is_flag=True, default=False,
              help="Withhold the per-message time + working-directory context the web "
                   "chat injects, for a terse scriptable echo. By default `chat` injects "
                   "that context so the reply mirrors a browser turn; --no-context opts "
                   "out (cleaner output, but no longer browser-identical).")
@click.argument("prompt")
def chat(agent_spec, demo, workspace, as_json, no_context, prompt):
    """Run ONE turn against the agent and print the assistant reply to stdout.

    The headless companion to the web stage - prompt in, answer out, with no server
    and no SSE dance. Keyless-testable with ``--demo``; honors the same
    ``--workspace`` / ``langstage.toml`` / ``LANGSTAGE_*`` resolution as ``run``.
    Reuses the same streaming core the server drives (the shared ``SessionAdapter``)
    **and injects the same per-message context (current time + resolved workspace) the
    web chat does**, so for the same prompt the reply is genuinely what a browser would
    render, buffered into one turn. That makes it a faithful readiness gate even for a
    time-aware or workspace-aware agent (including the built-in default agent, whose
    whole system prompt is about the workspace). Pass ``--no-context`` for the terse
    echo that omits that context - cleaner for scripting, but no longer browser-identical.

    Exits 1 if the agent errors (like ``check --live``) and 2 if the turn pauses on a
    human-in-the-loop interrupt, so it doubles as a readiness gate that also *shows*
    the answer. A paused turn prints what the agent is waiting for (each request and
    the decisions it allows) to stderr, then the ``langstage run`` / ``langstage-cli``
    command that runs the same agent where the decision can be made; the reply alone
    goes to stdout. Add ``--json``
    for a machine-readable object a pipeline can assert on: ``content``,
    ``tool_calls``, ``outcome`` (``complete`` / ``interrupted`` / ``error``), the
    ``interrupt`` (or null) and the ``error`` (or null), with ``outcome`` and
    ``interrupt`` as ``POST /api/chat/complete`` reports them.
    """
    if demo:
        if agent_spec:
            raise click.UsageError("--demo and --agent are mutually exclusive.")
        agent_spec = DEMO_AGENT_SPEC
    _note_unknown_toml_keys(AppConfig.resolve())  # gh #249
    try:
        # Reuse CoworkApp for agent-load + workspace + checkpointer resolution (the
        # exact wiring `run` uses), so `chat` resolves --workspace/toml/env the same
        # way — without starting a server. With no --agent that is the configured spec
        # (gh #143) or, with nothing configured, the built-in default agent (gh #187),
        # whose missing-`deepagents` hint surfaces here as it does for `run`. A load failure surfaces as a clean
        # one-line CLI error, mirroring `run` / `check`. (gh #90, #101)
        # Under --json the agent's import-time prints go to stderr so stdout stays pure
        # JSON (gh #140).
        app = CoworkApp(agent_spec=agent_spec, workspace=workspace, _stdout_to_stderr=as_json)
    except (RuntimeError, ValueError, FileNotFoundError, AttributeError, ImportError) as e:
        if as_json:
            # --json keeps its contract on a load failure too: the same object the
            # turn-error path prints, with the error formatted as `check --json` does,
            # so a `chat --json | jq` gate reads `.error` instead of failing to parse
            # (gh #189).
            import json as _json

            payload = _chat_payload("", [], "error", error=_load_error_detail(e))
            safe_print(_json.dumps(payload, indent=2))
            raise SystemExit(EXIT_FAIL) from e
        raise click.ClickException(str(e) or type(e).__name__) from e

    from langstage.oneturn import run_turn_sync
    from langstage.server import routes_chat

    # Enter the resolved workspace before the turn — the same chdir `run()` does via
    # `_enter_workspace()` (ADR 0006) — so a bring-your-own agent's raw relative file ops
    # (`Path("out.txt").write_text(...)`) land IN the workspace, where the file browser
    # shows them, instead of the launch cwd. Without this, `chat` injected a
    # `[Working directory: <workspace>]` line (below) while the process cwd stayed the
    # launch dir, so the agent's `os.getcwd()` and its relative writes disagreed with a
    # browser turn — the residual gap after #106 (gh #110). Do it unconditionally, before
    # building the context, so `--no-context` follows the workspace too. Restore the prior
    # cwd afterward so a library/embedded caller of this path isn't left with a changed cwd.
    prior_cwd = os.getcwd()
    app._enter_workspace()
    try:
        # Feed the agent the SAME per-message context (current time + resolved workspace)
        # the web paths inject via routes_chat.context_parts(), so a `langstage chat` turn
        # is genuinely identical to a browser turn - honoring the readiness-gate promise for
        # time-aware / workspace-aware agents (gh #106). CoworkApp above already resolved and
        # applied the workspace, so context_parts() reads the right one. --no-context restores
        # the terse "prompt in -> answer out" echo for scripting. No cwd (the CLI has no file
        # browser), so context reports the resolved workspace root - a browser's default folder.
        context = None if no_context else routes_chat.context_parts()
        result = run_turn_sync(app.agent, prompt, context_parts=context)
    finally:
        os.chdir(prior_cwd)

    paused = result.outcome == "interrupted"
    # A pause is not an error: the run is fine but waits for a decision (ADR 0007).
    error = None if result.ok or paused else (
        result.error or f"turn did not complete: {result.outcome}"
    )
    if as_json:
        import json as _json

        payload = _chat_payload(
            result.content, result.tool_calls, result.outcome,
            interrupt=result.interrupt if paused else None, error=error,
            interrupts=result.interrupts if paused else (),
        )
        safe_print(_json.dumps(payload, indent=2))
    else:
        if result.content:
            # Encoding-tolerant so an emoji/CJK/arrow in the reply can't crash the
            # turn (and falsely exit 1) on a cp1252 console. (gh #115)
            safe_print(result.content)
        # The reply alone goes to stdout, so `reply=$(langstage chat ...)` stays clean;
        # what the agent waits for and any error go to stderr (gh #203).
        if paused:
            # ...then how to answer it, naming the agent that ran (gh #205).
            hint = _decide_hint_lines(
                None if demo else (agent_spec or app.config.agent_spec), demo, workspace
            )
            safe_print("\n".join([*_paused_lines(result), *hint]), file=sys.stderr)
        elif error:
            safe_print(f"Error: {error}", file=sys.stderr)

    if paused:
        # Paused for human input: the run is fine but needs a decision (ADR 0007).
        raise SystemExit(EXIT_PAUSED)
    if not result.ok:
        raise SystemExit(EXIT_FAIL)


if __name__ == "__main__":
    main()
