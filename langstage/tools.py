from typing import Any, Dict, List, Optional
import sys
import io
import os
import traceback
import subprocess
import threading
import platform
from collections import OrderedDict
from contextlib import redirect_stdout, redirect_stderr, contextmanager

from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tools import tool as langchain_tool

try:
    from langgraph.prebuilt import ToolRuntime
except ImportError:  # an older langgraph: canvas calls fall back to completion order
    ToolRuntime = Any  # type: ignore[misc,assignment]

from .config import WORKSPACE_ROOT, VIRTUAL_FS
from .canvas import parse_canvas_object, load_canvas_from_markdown, export_canvas_to_markdown


# =============================================================================


# Memory limit for cell execution. Default 512 MB; set LANGSTAGE_CELL_MEMORY_LIMIT_MB.
# The older DEEPAGENT_/COWORK_ names still work with a deprecation notice, and a
# malformed or non-positive value falls back to the default instead of raising on
# import (gh #139).
_CELL_MEMORY_DEFAULT_MB = 512


def _cell_memory_limit_mb() -> int:
    import warnings

    raw = os.environ.get("LANGSTAGE_CELL_MEMORY_LIMIT_MB")
    if raw is None:
        for legacy in ("DEEPAGENT_CELL_MEMORY_LIMIT_MB", "COWORK_CELL_MEMORY_LIMIT_MB"):
            raw = os.environ.get(legacy)
            if raw is not None:
                warnings.warn(
                    f"{legacy} is deprecated; use LANGSTAGE_CELL_MEMORY_LIMIT_MB.",
                    DeprecationWarning,
                    stacklevel=2,
                )
                break
    if raw is None:
        return _CELL_MEMORY_DEFAULT_MB
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        print(
            f"Note: ignoring invalid cell memory limit {raw!r}; "
            f"using {_CELL_MEMORY_DEFAULT_MB} MB.",
            file=sys.stderr,
        )
        return _CELL_MEMORY_DEFAULT_MB
    return value


CELL_MEMORY_LIMIT_MB = _cell_memory_limit_mb()
CELL_MEMORY_LIMIT_BYTES = CELL_MEMORY_LIMIT_MB * 1024 * 1024


@contextmanager
def memory_limit(max_bytes: int = CELL_MEMORY_LIMIT_BYTES):
    """Context manager to set memory limits for code execution on Linux.

    On Linux, uses resource.setrlimit() to set soft memory limit.
    On other platforms (macOS, Windows), this is a no-op as they don't
    support RLIMIT_AS in the same way or at all.

    The limit applies to the virtual address space (RLIMIT_AS) which
    will cause MemoryError when exceeded rather than OOM kill.

    Args:
        max_bytes: Maximum memory in bytes. Default from CELL_MEMORY_LIMIT_BYTES.
    """
    if platform.system() != "Linux":
        # Memory limits via resource module only work reliably on Linux
        yield
        return

    try:
        import resource
    except ImportError:
        yield
        return

    # Get current limits
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)

    try:
        # Set new soft limit (don't exceed hard limit)
        new_soft = min(max_bytes, hard) if hard != resource.RLIM_INFINITY else max_bytes
        resource.setrlimit(resource.RLIMIT_AS, (new_soft, hard))
        yield
    finally:
        # Restore original limits
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))


# Serializes cell runs on the shared IPython InteractiveShell singleton (gh #157).
_ipython_lock = threading.Lock()


# Thread-local storage for current session context
# This allows tools to know which session they're operating in
_tool_context = threading.local()


def set_tool_session_context(session_id: Optional[str]) -> None:
    """Set the current session context for tool operations.

    This should be called before invoking agent tools in virtual FS mode.
    """
    _tool_context.session_id = session_id


def get_tool_session_context() -> Optional[str]:
    """Get the current session context for tool operations."""
    return getattr(_tool_context, 'session_id', None)


def clear_tool_session_context() -> None:
    """Clear the current session context."""
    _tool_context.session_id = None


def _get_workspace_root_for_context() -> Any:
    """Get the appropriate workspace root based on current context.

    Returns VirtualFilesystem in virtual FS mode with session context,
    otherwise returns the physical WORKSPACE_ROOT path.
    """
    # Import config dynamically to get current value (in case it changed)
    from . import config as cfg
    if cfg.VIRTUAL_FS:
        session_id = get_tool_session_context()
        if session_id:
            from .virtual_fs import get_session_manager
            fs = get_session_manager().get_filesystem(session_id)
            if fs is not None:
                return fs
    return cfg.WORKSPACE_ROOT


# =============================================================================
# JUPYTER-LIKE CODE EXECUTION TOOLS
# =============================================================================

class NotebookState:
    """
    Maintains persistent state for Jupyter-like code execution.

    This class manages:
    - An ordered list of code cells (the "script")
    - A persistent namespace for variable state across cells
    - Execution history and outputs
    - Canvas items generated during cell execution

    In virtual filesystem mode, file operations are restricted and virtual
    filesystem helpers are provided instead.
    """

    def __init__(self, session_id: Optional[str] = None):
        self._cells: List[Dict[str, Any]] = []
        self._namespace: Dict[str, Any] = {}
        self._execution_count: int = 0
        self._ipython_shell = None
        self._session_id = session_id
        # Tracks the most recently executed cell so canvas items added right
        # after a cell execution can record their provenance.
        self._last_executed_cell: Optional[Dict[str, int]] = None
        self._initialize_namespace()

    @property
    def last_executed_cell(self) -> Optional[Dict[str, int]]:
        """Return `{cell_index, execution_count}` for the last executed cell."""
        return self._last_executed_cell

    def _initialize_namespace(self):
        """Initialize the namespace with common imports and utilities."""
        # Pre-populate with commonly used modules
        # In virtual FS mode, we provide virtual filesystem helpers
        if VIRTUAL_FS:
            init_code = """
import sys
import json

# Data science essentials (imported if available)
try:
    import pandas as pd
except (ImportError, AttributeError):
    pd = None

try:
    import numpy as np
except (ImportError, AttributeError):
    np = None

try:
    import matplotlib
    matplotlib.use('Agg')  # Non-interactive backend
    import matplotlib.pyplot as plt
except (ImportError, AttributeError):
    plt = None

try:
    import plotly.express as px
    import plotly.graph_objects as go
except (ImportError, AttributeError):
    px = None
    go = None

# Note: In virtual filesystem mode, standard file operations (open, os.listdir, etc.)
# are not available. Use the provided vfs_* functions instead.
"""
        else:
            init_code = """
import sys
import os
import json
from pathlib import Path

# Data science essentials (imported if available)
try:
    import pandas as pd
except (ImportError, AttributeError):
    pd = None

try:
    import numpy as np
except (ImportError, AttributeError):
    np = None

try:
    import matplotlib
    matplotlib.use('Agg')  # Non-interactive backend
    import matplotlib.pyplot as plt
except (ImportError, AttributeError):
    plt = None

try:
    import plotly.express as px
    import plotly.graph_objects as go
except (ImportError, AttributeError):
    px = None
    go = None
"""
        # Execute initialization silently
        try:
            exec(init_code, self._namespace)
        except Exception:
            pass  # Ignore import errors for optional packages

        # In virtual FS mode, inject virtual filesystem helpers
        if VIRTUAL_FS:
            self._inject_virtual_fs_helpers()

    def _inject_virtual_fs_helpers(self):
        """Inject virtual filesystem helper functions into the namespace."""
        from .virtual_fs import get_session_manager

        session_id = self._session_id

        def vfs_read_file(path: str) -> str:
            """Read a text file from the virtual filesystem."""
            if not session_id:
                raise RuntimeError("No session ID available for virtual filesystem")
            fs = get_session_manager().get_filesystem(session_id)
            if not fs:
                raise RuntimeError(f"Session {session_id} not found")
            return fs.read_text(path)

        def vfs_write_file(path: str, content: str) -> int:
            """Write content to a file in the virtual filesystem."""
            if not session_id:
                raise RuntimeError("No session ID available for virtual filesystem")
            fs = get_session_manager().get_filesystem(session_id)
            if not fs:
                raise RuntimeError(f"Session {session_id} not found")
            return fs.write_text(path, content)

        def vfs_list_dir(path: str = "/workspace") -> list:
            """List files in a directory in the virtual filesystem."""
            if not session_id:
                raise RuntimeError("No session ID available for virtual filesystem")
            fs = get_session_manager().get_filesystem(session_id)
            if not fs:
                raise RuntimeError(f"Session {session_id} not found")
            return fs.listdir(path)

        def vfs_exists(path: str) -> bool:
            """Check if a file or directory exists in the virtual filesystem."""
            if not session_id:
                raise RuntimeError("No session ID available for virtual filesystem")
            fs = get_session_manager().get_filesystem(session_id)
            if not fs:
                raise RuntimeError(f"Session {session_id} not found")
            return fs.exists(path)

        def vfs_mkdir(path: str, parents: bool = True) -> None:
            """Create a directory in the virtual filesystem."""
            if not session_id:
                raise RuntimeError("No session ID available for virtual filesystem")
            fs = get_session_manager().get_filesystem(session_id)
            if not fs:
                raise RuntimeError(f"Session {session_id} not found")
            fs.mkdir(path, parents=parents, exist_ok=True)

        # Inject the helpers
        self._namespace["vfs_read_file"] = vfs_read_file
        self._namespace["vfs_write_file"] = vfs_write_file
        self._namespace["vfs_list_dir"] = vfs_list_dir
        self._namespace["vfs_exists"] = vfs_exists
        self._namespace["vfs_mkdir"] = vfs_mkdir

        # Add a notice about virtual FS mode
        self._namespace["__VFS_MODE__"] = True

    def _get_ipython(self):
        """Get or create an IPython InteractiveShell for enhanced execution."""
        if self._ipython_shell is None:
            try:
                from IPython.core.interactiveshell import InteractiveShell
                self._ipython_shell = InteractiveShell.instance()
                # Share the namespace
                self._ipython_shell.user_ns = self._namespace
            except ImportError:
                # IPython not available, will use exec() fallback
                pass
        return self._ipython_shell

    @property
    def cells(self) -> List[Dict[str, Any]]:
        """Return a copy of all cells."""
        return [cell.copy() for cell in self._cells]

    @property
    def namespace(self) -> Dict[str, Any]:
        """Return the current namespace (variable state)."""
        return self._namespace

    def get_cell(self, cell_index: int) -> Optional[Dict[str, Any]]:
        """Get a cell by index."""
        if 0 <= cell_index < len(self._cells):
            return self._cells[cell_index].copy()
        return None

    def add_cell(self, code: str, cell_type: str = "code") -> Dict[str, Any]:
        """Add a new cell to the end of the script."""
        cell = {
            "index": len(self._cells),
            "type": cell_type,
            "source": code,
            "execution_count": None,
            "outputs": [],
            "status": "pending"
        }
        self._cells.append(cell)
        return cell.copy()

    def insert_cell(self, index: int, code: str, cell_type: str = "code") -> Dict[str, Any]:
        """Insert a cell at a specific index."""
        if index < 0:
            index = 0
        if index > len(self._cells):
            index = len(self._cells)

        cell = {
            "index": index,
            "type": cell_type,
            "source": code,
            "execution_count": None,
            "outputs": [],
            "status": "pending"
        }
        self._cells.insert(index, cell)

        # Update indices for subsequent cells
        for i in range(index + 1, len(self._cells)):
            self._cells[i]["index"] = i

        return cell.copy()

    def modify_cell(self, cell_index: int, new_code: str) -> Dict[str, Any]:
        """Modify the code in an existing cell."""
        if not (0 <= cell_index < len(self._cells)):
            return {
                "error": f"Cell index {cell_index} out of range. Valid range: 0-{len(self._cells) - 1}"
            }

        self._cells[cell_index]["source"] = new_code
        self._cells[cell_index]["status"] = "modified"
        self._cells[cell_index]["outputs"] = []  # Clear previous outputs

        return self._cells[cell_index].copy()

    def delete_cell(self, cell_index: int) -> Dict[str, Any]:
        """Delete a cell by index."""
        if not (0 <= cell_index < len(self._cells)):
            return {
                "error": f"Cell index {cell_index} out of range. Valid range: 0-{len(self._cells) - 1}"
            }

        deleted_cell = self._cells.pop(cell_index)

        # Update indices for subsequent cells
        for i in range(cell_index, len(self._cells)):
            self._cells[i]["index"] = i

        return {"deleted": deleted_cell, "remaining_cells": len(self._cells)}

    def execute_cell(self, cell_index: int) -> Dict[str, Any]:
        """Execute a single cell and capture its output."""
        if not (0 <= cell_index < len(self._cells)):
            return {
                "error": f"Cell index {cell_index} out of range. Valid range: 0-{len(self._cells) - 1}"
            }

        cell = self._cells[cell_index]

        if cell["type"] != "code":
            return {
                "index": cell_index,
                "type": cell["type"],
                "source": cell["source"],
                "output": "(markdown cell - not executed)",
                "status": "skipped"
            }

        self._execution_count += 1
        cell["execution_count"] = self._execution_count

        # Capture stdout and stderr
        stdout_capture = io.StringIO()
        stderr_capture = io.StringIO()

        result = {
            "index": cell_index,
            "execution_count": self._execution_count,
            "source": cell["source"],
            "stdout": "",
            "stderr": "",
            "result": None,
            "error": None,
            "status": "success",
        }

        try:
            # Apply memory limit on Linux to prevent OOM kills
            with memory_limit():
                # Try IPython first for better execution handling
                ipython = self._get_ipython()

                if ipython is not None:
                    # Use IPython's run_cell for magic commands support. The shell is
                    # a process-wide singleton shared by every session's notebook, so
                    # bind it to THIS notebook's namespace for the run, serialized
                    # (gh #157).
                    with _ipython_lock, redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                        ipython.user_ns = self._namespace
                        exec_result = ipython.run_cell(cell["source"], store_history=True)

                    result["stdout"] = stdout_capture.getvalue()
                    result["stderr"] = stderr_capture.getvalue()

                    if exec_result.success:
                        if exec_result.result is not None:
                            result["result"] = repr(exec_result.result)
                    else:
                        if exec_result.error_in_exec:
                            result["error"] = str(exec_result.error_in_exec)
                            result["status"] = "error"
                        elif exec_result.error_before_exec:
                            result["error"] = str(exec_result.error_before_exec)
                            result["status"] = "error"
                else:
                    # Fallback to exec() if IPython is not available
                    with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                        # Compile to check for expression vs statement
                        code = cell["source"].strip()

                        # Try to evaluate as expression first (to get return value)
                        try:
                            # Check if it's a simple expression
                            compiled = compile(code, "<cell>", "eval")
                            exec_result = eval(compiled, self._namespace)
                            if exec_result is not None:
                                result["result"] = repr(exec_result)
                        except SyntaxError:
                            # It's a statement, execute it
                            exec(code, self._namespace)

                    result["stdout"] = stdout_capture.getvalue()
                    result["stderr"] = stderr_capture.getvalue()

        except MemoryError:
            result["error"] = f"MemoryError: Cell execution exceeded memory limit ({CELL_MEMORY_LIMIT_MB} MB). Try processing data in smaller chunks."
            result["status"] = "error"
            result["stdout"] = stdout_capture.getvalue()
            result["stderr"] = stderr_capture.getvalue()
        except Exception:
            result["error"] = traceback.format_exc()
            result["status"] = "error"
            result["stdout"] = stdout_capture.getvalue()
            result["stderr"] = stderr_capture.getvalue()

        # Store outputs in cell
        cell["outputs"] = [result]
        cell["status"] = result["status"]

        # Record provenance: if this cell ran (success or error), it's the
        # most recent cell context for any canvas items added right after.
        self._last_executed_cell = {
            "cell_index": cell_index,
            "execution_count": self._execution_count,
        }

        return result

    def execute_all(self) -> List[Dict[str, Any]]:
        """Execute all cells in order."""
        results = []
        for i in range(len(self._cells)):
            results.append(self.execute_cell(i))
        return results

    def get_script(self) -> str:
        """Get all code cells concatenated as a single script."""
        code_cells = [cell["source"] for cell in self._cells if cell["type"] == "code"]
        return "\n\n".join(code_cells)

    def get_variables(self) -> Dict[str, str]:
        """Get a summary of user-defined variables in the namespace."""
        # Filter out modules, builtins, and private variables
        user_vars = {}
        for name, value in self._namespace.items():
            if name.startswith("_"):
                continue
            if isinstance(value, type(sys)):  # Skip modules
                continue
            if callable(value) and hasattr(value, "__module__"):
                # Skip imported functions
                if value.__module__ != "__main__" and value.__module__ not in [None, "builtins"]:
                    continue
            try:
                # Get a short repr
                value_repr = repr(value)
                if len(value_repr) > 100:
                    value_repr = value_repr[:97] + "..."
                user_vars[name] = f"{type(value).__name__}: {value_repr}"
            except Exception:
                user_vars[name] = f"{type(value).__name__}: <unable to repr>"
        return user_vars

    def reset(self):
        """Reset the notebook state (clear all cells and namespace)."""
        self._cells = []
        self._namespace = {}
        self._execution_count = 0
        self._initialize_namespace()
        return {"status": "reset", "message": "Notebook state cleared"}


# One NotebookState per session (gh #157). Every agent run — the interactive chat,
# each task-board run, each scheduled run — gets its own cells and variable
# namespace, keyed by the run's ``thread_id`` (the session id the SessionAdapter and
# the checkpointer already use; ``task-<id>`` for board/scheduled runs). Previously
# all runs shared the one global notebook below, so a background run could read the
# chat's variables or reset_notebook() them away.
#
# ``_notebook_state`` remains the default for callers with no session (direct
# Python use of the tools outside an agent run).
_notebook_state = NotebookState()
_session_notebook_states: "OrderedDict[str, NotebookState]" = OrderedDict()
_session_notebook_lock = threading.Lock()
# Bound on retained per-session notebooks. Background runs each get their own, so
# without a cap a long-running server with frequent schedules would keep every
# run's namespace (dataframes and all) forever. Least-recently-used is evicted.
_MAX_SESSION_NOTEBOOKS = 64


def _current_session_id() -> Optional[str]:
    """The session the current tool call belongs to.

    Inside an agent run this is the LangGraph run's ``configurable.thread_id``
    (tools execute within the run's config context, including in worker threads).
    Otherwise it falls back to an explicit :func:`set_tool_session_context`.
    """
    config = var_child_runnable_config.get()
    if config:
        thread_id = (config.get("configurable") or {}).get("thread_id")
        if thread_id:
            return str(thread_id)
    return get_tool_session_context()


def get_notebook_state(session_id: Optional[str] = None) -> NotebookState:
    """Get the notebook state for a session (created on first use).

    With no session id, returns the shared default NotebookState.
    """
    if not session_id:
        return _notebook_state

    with _session_notebook_lock:
        state = _session_notebook_states.get(session_id)
        if state is None:
            state = _session_notebook_states[session_id] = NotebookState(session_id=session_id)
            while len(_session_notebook_states) > _MAX_SESSION_NOTEBOOKS:
                _session_notebook_states.popitem(last=False)
        else:
            _session_notebook_states.move_to_end(session_id)
        return state


def release_notebook_state(session_id: str) -> None:
    """Drop a session's notebook (e.g. when the session is deleted)."""
    with _session_notebook_lock:
        _session_notebook_states.pop(session_id, None)


def _current_notebook() -> NotebookState:
    return get_notebook_state(_current_session_id())


def create_cell(code: str, cell_type: str = "code") -> Dict[str, Any]:
    """
    Create a new code or markdown cell and add it to the end of the script.

    This simulates creating a new cell in a Jupyter notebook. The cell is added
    but not executed - use execute_cell() to run it.

    Args:
        code: The Python code or markdown content for the cell
        cell_type: Either "code" or "markdown" (default: "code")

    Returns:
        Dictionary with cell information including:
        - index: The cell's position in the notebook
        - type: The cell type
        - source: The cell's code/content
        - status: "pending" (not yet executed)

    Examples:
        # Create a code cell
        create_cell("x = 42\\nprint(f'x = {x}')")

        # Create a markdown cell
        create_cell("## Analysis Results", cell_type="markdown")
    """
    return _current_notebook().add_cell(code, cell_type)


def insert_cell(index: int, code: str, cell_type: str = "code") -> Dict[str, Any]:
    """
    Insert a new cell at a specific position in the script.

    This is useful when you need to add code between existing cells,
    such as adding a missing import or intermediate calculation.

    Args:
        index: Position to insert the cell (0-based). Cells after this
               position will be shifted down.
        code: The Python code or markdown content
        cell_type: Either "code" or "markdown" (default: "code")

    Returns:
        Dictionary with cell information including index and status

    Examples:
        # Insert an import at the beginning
        insert_cell(0, "import pandas as pd")

        # Insert a cell between cells 2 and 3
        insert_cell(3, "intermediate_result = process(data)")
    """
    return _current_notebook().insert_cell(index, code, cell_type)


def modify_cell(cell_index: int, new_code: str) -> Dict[str, Any]:
    """
    Modify the code in an existing cell.

    Use this to fix errors, update logic, or refine code in a cell.
    The cell's outputs are cleared and status set to "modified".
    You'll need to re-execute the cell to see the new results.

    Args:
        cell_index: The index of the cell to modify (0-based)
        new_code: The new code to replace the existing code

    Returns:
        Dictionary with updated cell information, or error if index invalid

    Examples:
        # Fix a typo in cell 2
        modify_cell(2, "result = data.groupby('category').mean()")

        # Update a calculation
        modify_cell(0, "threshold = 0.95  # Updated from 0.9")
    """
    return _current_notebook().modify_cell(cell_index, new_code)


def delete_cell(cell_index: int) -> Dict[str, Any]:
    """
    Delete a cell from the script.

    Removes the cell at the specified index. Subsequent cells will have
    their indices updated. Note: This does NOT undo any side effects
    from executing the deleted cell (variables remain in namespace).

    Args:
        cell_index: The index of the cell to delete (0-based)

    Returns:
        Dictionary with deleted cell info and remaining cell count

    Examples:
        # Remove cell 3
        delete_cell(3)
    """
    return _current_notebook().delete_cell(cell_index)


def execute_cell(cell_index: int) -> Dict[str, Any]:
    """
    Execute a single cell and return its output.

    Runs the code in the specified cell within the persistent namespace.
    Variables created or modified will be available to subsequent cells.
    Captures stdout, stderr, and the cell's return value (if any).

    Args:
        cell_index: The index of the cell to execute (0-based)

    Returns:
        Dictionary containing:
        - index: Cell index
        - execution_count: Global execution counter
        - source: The executed code
        - stdout: Captured print() output
        - stderr: Captured error output
        - result: Return value of the last expression (if any)
        - error: Error traceback (if execution failed)
        - status: "success" or "error"

    Examples:
        # Execute the first cell
        execute_cell(0)

        # Execute and check for errors
        result = execute_cell(2)
        if result["status"] == "error":
            print(result["error"])
    """
    return _current_notebook().execute_cell(cell_index)


def execute_all_cells() -> List[Dict[str, Any]]:
    """
    Execute all cells in the script in order.

    Runs each cell sequentially from the beginning. Useful for
    re-running the entire notebook after modifications.

    Returns:
        List of execution results for each cell

    Examples:
        # Run entire notebook
        results = execute_all_cells()
        errors = [r for r in results if r.get("status") == "error"]
    """
    return _current_notebook().execute_all()


def get_script() -> Dict[str, Any]:
    """
    Get the complete script and current state.

    Returns all cells, the concatenated code, and current variable state.
    Useful for reviewing the notebook or exporting the code.

    Returns:
        Dictionary containing:
        - cells: List of all cells with their content and outputs
        - script: All code cells concatenated as a single script
        - variables: Summary of user-defined variables
        - cell_count: Total number of cells

    Examples:
        # Review current state
        state = get_script()
        print(f"Notebook has {state['cell_count']} cells")
        print(state['script'])
    """
    nb = _current_notebook()
    return {
        "cells": nb.cells,
        "script": nb.get_script(),
        "variables": nb.get_variables(),
        "cell_count": len(nb.cells)
    }


def get_variables() -> Dict[str, str]:
    """
    Get a summary of all user-defined variables in the namespace.

    Returns variable names with their types and values (truncated if long).
    Useful for understanding what data is available for use in new cells.

    Returns:
        Dictionary mapping variable names to "type: value" strings

    Examples:
        # Check available variables
        vars = get_variables()
        for name, info in vars.items():
            print(f"{name}: {info}")
    """
    return _current_notebook().get_variables()


def reset_notebook() -> Dict[str, Any]:
    """
    Reset the notebook state completely.

    Clears all cells and resets the namespace to its initial state.
    Use with caution - this cannot be undone.

    Returns:
        Dictionary confirming the reset

    Examples:
        # Start fresh
        reset_notebook()
    """
    return _current_notebook().reset()


# =============================================================================
# CANVAS TOOLS
# =============================================================================

def _resolve_source_cell(
    source_cell: Optional[int],
    execution_count: Optional[int],
) -> tuple[Optional[int], Optional[int]]:
    """Fill in provenance from the most recently executed notebook cell if unset."""
    if source_cell is not None:
        return source_cell, execution_count

    state = _current_notebook()
    last = state.last_executed_cell
    if last is None:
        return None, execution_count
    return last.get("cell_index"), execution_count if execution_count is not None else last.get("execution_count")


# The canvas is one file that each tool loads, changes and writes back. A model often
# issues several canvas calls in one message, and the agent's tool node runs them in
# parallel, so unguarded read-modify-writes lost items. One lock serializes them.
_CANVAS_LOCK = threading.RLock()

# Those parallel calls finish in any order, so items landed in completion order and a
# section heading could end up below its own content (gh #218). A call run by a tool
# node gets a `runtime` (hidden from the model) that names the message that requested
# it; the item goes in before any sibling the model listed after it, so one message's
# items keep the order the model asked for. Keyed by the requesting message (its id, or
# its thread and place in the history) plus its tool-call ids: call ids are only unique
# within one message, so a later turn reusing ``c0``, ``c1`` must not find an earlier
# turn's batch (gh #258). The value maps each placed call's index to its item id.
# Guarded by _CANVAS_LOCK.
_CANVAS_BATCHES: "OrderedDict[tuple, Dict[int, Any]]" = OrderedDict()
_CANVAS_BATCH_LIMIT = 64


def _canvas_call_position(runtime: Any) -> Optional[tuple]:
    """``(batch key of the requesting message, this call's index)``, or None when the
    call came alone, from outside a tool node, or its message can't be found."""
    call_id = getattr(runtime, "tool_call_id", None)
    state = getattr(runtime, "state", None)
    messages = state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
    if not call_id or not messages:
        return None
    for place in range(len(messages) - 1, -1, -1):
        message = messages[place]
        calls = getattr(message, "tool_calls", None) or []
        ids = tuple(str(call.get("id") or "") for call in calls)
        if call_id in ids:
            if len(ids) < 2:
                return None
            # LangGraph's message reducer gives every message an id; without one, the
            # thread and the message's place in it tell turns apart.
            message_key = getattr(message, "id", None) or (_runtime_thread_id(runtime), place)
            return ((message_key, ids), ids.index(call_id))
    return None


def _runtime_thread_id(runtime: Any) -> Optional[str]:
    config = getattr(runtime, "config", None)
    configurable = config.get("configurable") if isinstance(config, dict) else None
    return configurable.get("thread_id") if isinstance(configurable, dict) else None


def _place_canvas_item(items: List[Dict[str, Any]], parsed: Dict[str, Any],
                       workspace_root: Any, runtime: Any) -> None:
    """Add ``parsed`` to ``items``: at the end, or in its message's requested order.
    The caller holds _CANVAS_LOCK."""
    position = _canvas_call_position(runtime)
    if position is None:
        items.append(parsed)
        return
    batch, index = position
    key = (str(workspace_root), batch)
    placed = _CANVAS_BATCHES.get(key)
    if placed is None:
        placed = _CANVAS_BATCHES[key] = {}
        while len(_CANVAS_BATCHES) > _CANVAS_BATCH_LIMIT:
            _CANVAS_BATCHES.popitem(last=False)
    later = {item_id for i, item_id in placed.items() if i > index and item_id}
    at = next((n for n, item in enumerate(items) if item.get("id") in later), len(items))
    items.insert(at, parsed)
    placed[index] = parsed.get("id")


def add_to_canvas(
    content: Any,
    title: Optional[str] = None,
    item_id: Optional[str] = None,
    source_cell: Optional[int] = None,
    runtime: ToolRuntime = None,
) -> str:
    """Add an item to the canvas for visualization. Canvas is like a note-taking tool where
    you can store charts, dataframes, images, and markdown text for the user to see.

    The canvas is backed by .canvas/canvas.md in the workspace. Items are written directly
    to the file so the UI can render the latest state.

    Args:
        content: Can be a pandas DataFrame, matplotlib Figure, plotly Figure,
                PIL Image, dictionary (for Plotly JSON), or string (for Markdown)
        title: Optional title for the canvas item (displayed as a header)
        item_id: Optional unique ID for the item. If provided, can be used to update
                or remove the item later. Auto-generated if not provided.
        source_cell: Optional explicit cell index that produced this item. If omitted,
                the most recently executed cell is used automatically.
        runtime: Injected by the agent's tool node (the model never sees it); keeps
                items requested together in one message in the order requested.

    Returns:
        Confirmation string describing what was added.

    Examples:
        # Add a DataFrame with a title
        import pandas as pd
        df = pd.DataFrame({"A": [1, 2, 3], "B": [4, 5, 6]})
        add_to_canvas(df, title="Sales Data")

        # Add a Matplotlib chart with a custom ID for later updates
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots()
        ax.plot([1, 2, 3], [1, 4, 9])
        add_to_canvas(fig, title="Growth Chart", item_id="growth_chart")

        # Add Markdown text
        add_to_canvas("## Key Findings\\n- Point 1\\n- Point 2", title="Summary")

        # Update an existing item by using the same ID
        add_to_canvas(new_fig, item_id="growth_chart")  # Replaces the previous chart
    """
    try:
        workspace_root = _get_workspace_root_for_context()
        src_cell, exec_count = _resolve_source_cell(source_cell, None)

        # Parse the content into canvas format
        parsed = parse_canvas_object(
            content,
            workspace_root=workspace_root,
            title=title,
            item_id=item_id,
            source_cell=src_cell,
            execution_count=exec_count,
        )

        # Load existing items, append new one, write back
        with _CANVAS_LOCK:
            items = load_canvas_from_markdown(workspace_root)

            # If item_id provided and already exists, replace it
            if item_id:
                items = [item for item in items if item.get("id") != item_id]

            _place_canvas_item(items, parsed, workspace_root, runtime)
            export_canvas_to_markdown(items, workspace_root)

        item_type = parsed.get("type", "item")
        item_title = parsed.get("title", parsed.get("id", ""))
        return f"Added {item_type} to canvas: {item_title}"
    except Exception as e:
        return f"Failed to add to canvas: {e}"


def update_canvas_item(
    item_id: str,
    content: Any,
    title: Optional[str] = None,
    source_cell: Optional[int] = None,
    runtime: ToolRuntime = None,
) -> str:
    """Update an existing canvas item by its ID. If the item doesn't exist, it will be added.

    This is useful for updating charts or data that change over time, like progress
    indicators, live data visualizations, or iteratively refined content.

    Args:
        item_id: The unique ID of the canvas item to update
        content: The new content (DataFrame, Figure, Image, string, etc.)
        title: Optional new title for the item

    Returns:
        Confirmation string.

    Examples:
        # Create an initial chart
        add_to_canvas(initial_fig, title="Progress", item_id="progress_chart")

        # Later, update it with new data
        update_canvas_item("progress_chart", updated_fig)

        # Update with a new title too
        update_canvas_item("progress_chart", final_fig, title="Final Results")
    """
    try:
        workspace_root = _get_workspace_root_for_context()
        src_cell, exec_count = _resolve_source_cell(source_cell, None)

        parsed = parse_canvas_object(
            content,
            workspace_root=workspace_root,
            title=title,
            item_id=item_id,
            source_cell=src_cell,
            execution_count=exec_count,
        )

        # Load existing items, replace matching ID or append
        with _CANVAS_LOCK:
            items = load_canvas_from_markdown(workspace_root)
            replaced = False
            for i, item in enumerate(items):
                if item.get("id") == item_id:
                    items[i] = parsed
                    replaced = True
                    break
            if not replaced:
                _place_canvas_item(items, parsed, workspace_root, runtime)

            export_canvas_to_markdown(items, workspace_root)
        return f"Updated canvas item: {item_id}"
    except Exception as e:
        return f"Failed to update canvas item: {e}"


def add_canvas_section(title: str, level: int = 1, item_id: Optional[str] = None,
                       runtime: ToolRuntime = None) -> str:
    """Add a section header to the canvas to structure the report.

    Sections act as structural dividers — use them to group related items under
    a theme (Overview, Methodology, Findings, etc.). They render as headings
    in the canvas UI and exported reports.

    Args:
        title: The section heading text
        level: Heading level 1-6 (default 1, like an H1)
        item_id: Optional stable ID. Auto-generated if not provided.

    Returns:
        Confirmation string.

    Examples:
        add_canvas_section("Executive Summary")
        add_canvas_section("Data Quality Checks", level=2)
    """
    try:
        lvl = max(1, min(int(level), 6))
        payload = {"__canvas_kind__": "section", "text": title, "level": lvl}
        return add_to_canvas(payload, title=None, item_id=item_id, runtime=runtime)
    except Exception as e:
        return f"Failed to add section: {e}"


def reorder_canvas(item_ids: List[str]) -> str:
    """Reorder canvas items by providing the full list of item IDs in the new order.

    Any IDs not in the list are dropped; unknown IDs are ignored. Use this
    to restructure the report — e.g., move the summary to the top, push
    methodology to the end.

    Args:
        item_ids: List of canvas item IDs in the desired final order

    Returns:
        Confirmation string with the new count.

    Examples:
        # Get current items, rearrange, then reorder
        reorder_canvas(["summary_id", "chart_1", "chart_2", "conclusion_id"])
    """
    try:
        workspace_root = _get_workspace_root_for_context()
        with _CANVAS_LOCK:
            items = load_canvas_from_markdown(workspace_root)
            by_id = {item.get("id"): item for item in items if item.get("id")}

            # Build the new ordered list, preserving only items whose IDs appear
            new_items = [by_id[iid] for iid in item_ids if iid in by_id]

            if not new_items:
                return "No matching canvas items to reorder"

            export_canvas_to_markdown(new_items, workspace_root)
        return f"Reordered canvas: {len(new_items)} item(s)"
    except Exception as e:
        return f"Failed to reorder canvas: {e}"


def remove_canvas_item(item_id: str) -> str:
    """Remove a canvas item by its ID.

    Args:
        item_id: The unique ID of the canvas item to remove

    Returns:
        Confirmation string.

    Examples:
        # Add a temporary notification
        add_to_canvas("Processing...", title="Status", item_id="status_msg")

        # Remove it when done
        remove_canvas_item("status_msg")
    """
    try:
        workspace_root = _get_workspace_root_for_context()

        with _CANVAS_LOCK:
            items = load_canvas_from_markdown(workspace_root)
            original_count = len(items)
            items = [item for item in items if item.get("id") != item_id]

            if len(items) == original_count:
                return f"Canvas item not found: {item_id}"

            export_canvas_to_markdown(items, workspace_root)
        return f"Removed canvas item: {item_id}"
    except Exception as e:
        return f"Failed to remove canvas item: {e}"


# =============================================================================
# DISPLAY INLINE TOOL
# =============================================================================

@langchain_tool(response_format="content_and_artifact")
def display_inline(
    file_path: Any,
    title: Optional[str] = None,
    display_type: Optional[str] = None
) -> tuple[str, dict]:
    """Display a file to the user in a rich, interactive format inline in the chat.

    IMPORTANT: Always pass a file path, not raw content. Save your data to a file
    first (e.g. write a CSV, save a plot as PNG, export HTML to a file), then pass
    the file path to this tool. Passing raw strings, base64 data, or in-memory
    objects directly will produce rendering errors in the UI.

    This tool renders file content directly in the conversation for immediate
    visibility. Use this when you want the user to see results right away without
    navigating to the canvas. Supports images, HTML, Plotly charts, CSV/DataFrames,
    PDFs, JSON, and more.

    The full display data is sent as an artifact (not visible to the model) to avoid
    consuming context tokens. The model only sees a short confirmation message.

    Args:
        file_path: Path to the file to display. Must be a file path (absolute or
            relative to the workspace). Supported file types:
            - Images: .png, .jpg, .jpeg, .gif, .webp, .svg, .bmp, .ico
            - Documents: .html, .htm, .pdf
            - Data: .csv, .tsv, .json
            Do NOT pass raw content strings — save to a file first.
        title: Optional title displayed above the content
        display_type: Optional hint for how to render the content. One of:
            - "image": Force image rendering (PNG, JPEG, GIF, etc.)
            - "html": Force HTML rendering with preview
            - "plotly": Force Plotly chart rendering
            - "csv" or "dataframe": Force table rendering
            - "json": Force JSON rendering
            - "text": Force plain text rendering
            Auto-detected from file extension if not provided.

    Returns:
        Tuple of (content_for_model, artifact_for_ui):
        - content_for_model: Short confirmation string for the LLM
        - artifact_for_ui: Full display data dict for the UI

    Examples:
        # Show an image file
        display_inline("analysis_results.png", title="Results Chart")

        # Show a CSV file as a table
        display_inline("report.csv", title="Monthly Report")

        # Show an HTML file
        display_inline("output/dashboard.html", title="Dashboard")

        # Show a PDF
        display_inline("report.pdf", title="Final Report")
    """
    result_dict = _display_inline_impl(file_path, title, display_type)

    # Build a short stub for the model's context
    dt = result_dict.get("display_type", "content")
    t = result_dict.get("title") or dt
    status = result_dict.get("status", "success")
    if status == "error":
        stub = f"Display error: {result_dict.get('error', 'unknown error')}"
    else:
        stub = f"Displayed {dt} inline: {t}"

    return (stub, result_dict)


def _display_inline_impl(
    file_path: Any,
    title: Optional[str] = None,
    display_type: Optional[str] = None
) -> Dict[str, Any]:
    """Internal implementation of display_inline that returns a dict."""
    import base64
    import io
    import json
    from pathlib import PurePath

    result = {
        "type": "display_inline",
        "display_type": None,
        "title": title,
        "data": None,
        "preview": None,  # For thumbnails
        "downloadable": False,
        "status": "success",
        "error": None
    }

    try:
        # Get workspace root for file operations
        workspace_root = _get_workspace_root_for_context()

        # Detect content type and process accordingly
        obj_type = type(file_path).__name__
        obj_module = type(file_path).__module__

        # Handle file paths (strings that look like file paths)
        if isinstance(file_path, str) and not display_type:
            # Check if it's a file path
            if _is_file_path(file_path, workspace_root):
                return _process_file_for_display(file_path, workspace_root, title, display_type)

            # If it looks like a file path but doesn't exist, try to find it
            from pathlib import PurePath
            ext = PurePath(file_path).suffix.lower()
            known_file_extensions = {
                '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.ico',
                '.html', '.htm', '.csv', '.tsv', '.json', '.pdf'
            }
            if ext in known_file_extensions and "\n" not in file_path and len(file_path) < 500:
                # Try to find the file - check if just filename was passed
                found_path = _find_file_in_workspace(file_path, workspace_root)
                if found_path:
                    return _process_file_for_display(found_path, workspace_root, title, display_type)
                else:
                    # Return error - file not found
                    result["status"] = "error"
                    result["display_type"] = "error"
                    result["error"] = f"File not found: {file_path}"
                    result["data"] = f"Could not find file '{file_path}' in workspace. Make sure the file exists and the path is correct."
                    return result

            # Otherwise, check for explicit display types or treat as text/HTML
            if file_path.strip().startswith("<") and ">" in file_path:
                result["display_type"] = "html"
                result["data"] = file_path
                result["preview"] = file_path[:500] + "..." if len(file_path) > 500 else file_path
                return result

        # Handle explicit display_type for strings
        if isinstance(file_path, str) and display_type:
            if display_type == "html":
                # Check if it's a file path first
                if _is_file_path(file_path, workspace_root):
                    return _process_file_for_display(file_path, workspace_root, title, "html")
                result["display_type"] = "html"
                result["data"] = file_path
                result["preview"] = file_path[:500] + "..." if len(file_path) > 500 else file_path
                return result
            elif display_type == "text":
                result["display_type"] = "text"
                result["data"] = file_path
                return result
            elif display_type in ("csv", "dataframe"):
                # Check if it's a file path first
                if _is_file_path(file_path, workspace_root):
                    return _process_file_for_display(file_path, workspace_root, title, "csv")
                # Parse CSV string
                try:
                    return _process_csv_for_display(file_path, ",", title)
                except Exception as e:
                    result["display_type"] = "text"
                    result["data"] = file_path
                    result["error"] = f"Could not parse as CSV: {e}"
                    return result
            elif display_type == "json":
                # Check if it's a file path first
                if _is_file_path(file_path, workspace_root):
                    return _process_file_for_display(file_path, workspace_root, title, "json")
                result["display_type"] = "json"
                try:
                    result["data"] = json.loads(file_path) if isinstance(file_path, str) else file_path
                except json.JSONDecodeError:
                    result["data"] = file_path
                return result
            elif display_type == "image":
                # Assume it's base64 or file path
                if _is_file_path(file_path, workspace_root):
                    return _process_file_for_display(file_path, workspace_root, title, "image")
                result["display_type"] = "image"
                result["data"] = file_path  # Assume base64
                return result
            elif display_type == "plotly":
                # Check if it's a file path first
                if _is_file_path(file_path, workspace_root):
                    return _process_file_for_display(file_path, workspace_root, title, "plotly")
                result["display_type"] = "plotly"
                if isinstance(file_path, str):
                    result["data"] = json.loads(file_path)
                else:
                    result["data"] = file_path
                return result

        # Handle bytes (binary data - likely image)
        if isinstance(file_path, bytes):
            result["display_type"] = "image"
            result["data"] = base64.b64encode(file_path).decode('utf-8')
            return result

        # Handle pandas DataFrame
        if obj_module.startswith('pandas') and obj_type == 'DataFrame':
            return _process_dataframe_for_display(file_path, title)

        # Handle matplotlib Figure
        if obj_module.startswith('matplotlib') and 'Figure' in obj_type:
            buf = io.BytesIO()
            file_path.savefig(buf, format='png', bbox_inches='tight', dpi=100)
            buf.seek(0)
            img_data = buf.read()
            buf.close()

            result["display_type"] = "image"
            result["data"] = base64.b64encode(img_data).decode('utf-8')
            result["mime_type"] = "image/png"
            return result

        # Handle Plotly Figure
        if obj_module.startswith('plotly') and 'Figure' in obj_type:
            result["display_type"] = "plotly"
            result["data"] = json.loads(file_path.to_json())
            return result

        # Handle dict (check for Plotly JSON structure or serialization artifacts)
        if isinstance(file_path, dict):
            # Check if this looks like a serialized matplotlib/plotly reference (common mistake)
            if file_path.get('type') in ('matplotlib', 'plotly') and 'figure' in file_path:
                result["status"] = "error"
                result["display_type"] = "error"
                result["error"] = (
                    "Cannot display figure objects directly. The figure was serialized to a reference. "
                    "To display matplotlib figures, save them to a file first:\n"
                    "  fig.savefig('chart.png')\n"
                    "  display_inline('chart.png')\n"
                    "Or use add_to_canvas(fig) inside a notebook cell."
                )
                result["data"] = str(file_path)
                return result
            # Check for Plotly JSON structure
            if 'data' in file_path and isinstance(file_path.get('data'), list):
                result["display_type"] = "plotly"
                result["data"] = file_path
                return result
            else:
                result["display_type"] = "json"
                result["data"] = file_path
                return result

        # Handle PIL Image
        if obj_module.startswith('PIL') and 'Image' in obj_type:
            buf = io.BytesIO()
            file_path.save(buf, format='PNG')
            buf.seek(0)
            img_data = buf.read()
            buf.close()

            result["display_type"] = "image"
            result["data"] = base64.b64encode(img_data).decode('utf-8')
            result["mime_type"] = "image/png"
            return result

        # Handle list (could be data for table)
        if isinstance(file_path, list) and len(file_path) > 0:
            if isinstance(file_path[0], dict):
                # List of dicts - render as table
                try:
                    import pandas as pd
                    df = pd.DataFrame(file_path)
                    return _process_dataframe_for_display(df, title)
                except Exception:
                    result["display_type"] = "json"
                    result["data"] = file_path
                    return result
            else:
                result["display_type"] = "json"
                result["data"] = file_path
                return result

        # Default: convert to string
        result["display_type"] = "text"
        result["data"] = str(file_path)
        return result

    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)
        result["display_type"] = "error"
        result["data"] = f"Error processing content: {e}"
        return result


def _is_file_path(content: str, workspace_root: Any) -> bool:
    """Check if a string looks like a file path that exists."""
    if not content or len(content) > 500:  # Too long to be a path
        return False
    if "\n" in content:  # Contains newlines - not a path
        return False

    # Check for common file extensions
    from pathlib import Path, PurePath
    ext = PurePath(content).suffix.lower()
    known_extensions = {
        '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.ico',
        '.html', '.htm',
        '.csv', '.tsv',
        '.json',
        '.pdf'
    }

    if ext in known_extensions:
        from .file_utils import _get_path
        from .virtual_fs import VirtualFilesystem

        try:
            # For absolute paths with physical filesystem, check the path directly
            # This handles cases where an absolute path is passed that may be outside workspace
            if content.startswith('/') and not isinstance(workspace_root, VirtualFilesystem):
                abs_path = Path(content)
                return abs_path.exists() and abs_path.is_file()

            # For relative paths or VirtualFilesystem, use _get_path
            full_path = _get_path(workspace_root, content)
            return full_path.exists()
        except Exception:
            return False

    return False


def _find_file_in_workspace(filename: str, workspace_root: Any) -> Optional[str]:
    """Try to find a file in the workspace by searching common locations.

    Args:
        filename: The filename or path to search for
        workspace_root: The workspace root (Path or VirtualFilesystem)

    Returns:
        The relative path to the file if found, None otherwise
    """
    from pathlib import PurePath
    from .file_utils import _get_path

    # Extract just the filename if a path was provided
    basename = PurePath(filename).name

    # Locations to search (in order of priority)
    search_paths = [
        filename,  # As provided
        basename,  # Just the filename in root
        f".canvas/{basename}",  # In canvas folder
        f"output/{basename}",  # Common output folder
        f"outputs/{basename}",
        f"results/{basename}",
    ]

    # Also try the exact path as-is first
    for path in search_paths:
        try:
            full_path = _get_path(workspace_root, path)
            if full_path.exists() and full_path.is_file():
                return path
        except Exception:
            continue

    # Try recursive search for the filename (limited depth)
    try:
        from .virtual_fs import VirtualFilesystem
        if isinstance(workspace_root, VirtualFilesystem):
            # For VirtualFilesystem, check all files
            for file_path in workspace_root.glob("**/*"):
                if file_path.name == basename and file_path.is_file():
                    # Return relative path
                    return str(file_path).lstrip("/")
        else:
            # For physical filesystem
            import os
            for root, dirs, files in os.walk(workspace_root):
                # Limit depth to 3 levels
                rel_root = os.path.relpath(root, workspace_root)
                if rel_root.count(os.sep) > 3:
                    continue
                # Skip hidden directories
                dirs[:] = [d for d in dirs if not d.startswith('.')]
                if basename in files:
                    return os.path.relpath(os.path.join(root, basename), workspace_root)
    except Exception:
        pass

    return None


def _process_file_for_display(
    file_path: str,
    workspace_root: Any,
    title: Optional[str],
    display_type: Optional[str]
) -> Dict[str, Any]:
    """Process a file path and return display data."""
    import base64
    import json
    from pathlib import Path, PurePath
    from .file_utils import _get_path, read_file_content, get_file_download_data
    from .virtual_fs import VirtualFilesystem

    result = {
        "type": "display_inline",
        "display_type": None,
        "title": title,
        "data": None,
        "preview": None,
        "filename": PurePath(file_path).name,
        "file_path": file_path,
        "downloadable": True,
        "status": "success",
        "error": None
    }

    ext = PurePath(file_path).suffix.lower()

    # For absolute paths with physical filesystem, use the path directly
    is_absolute_physical = file_path.startswith('/') and not isinstance(workspace_root, VirtualFilesystem)
    if is_absolute_physical:
        full_path = Path(file_path)
    else:
        full_path = _get_path(workspace_root, file_path)

    if not full_path.exists():
        result["status"] = "error"
        result["error"] = f"File not found: {file_path}"
        return result

    # Image files
    image_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.ico'}
    if ext in image_exts or display_type == "image":
        b64, filename, mime = get_file_download_data(workspace_root, file_path)
        if b64:
            result["display_type"] = "image"
            result["data"] = b64
            result["mime_type"] = mime
            return result

    # HTML files
    if ext in {'.html', '.htm'} or display_type == "html":
        content, is_text, error = read_file_content(workspace_root, file_path)
        if content:
            result["display_type"] = "html"
            result["data"] = content
            result["preview"] = content[:1000] + "..." if len(content) > 1000 else content
            return result

    # CSV files
    if ext in {'.csv', '.tsv'} or display_type in ("csv", "dataframe"):
        content, is_text, error = read_file_content(workspace_root, file_path)
        if content:
            try:
                sep = '\t' if ext == '.tsv' else ','
                df_result = _process_csv_for_display(content, sep, title)
                df_result["filename"] = result["filename"]
                df_result["file_path"] = file_path
                df_result["downloadable"] = True
                return df_result
            except Exception as e:
                result["display_type"] = "text"
                result["data"] = content
                result["error"] = f"Could not parse as CSV: {e}"
                return result

    # JSON files (check for Plotly) or explicit plotly display_type
    if ext == '.json' or display_type in ("json", "plotly"):
        content, is_text, error = read_file_content(workspace_root, file_path)
        if content:
            try:
                data = json.loads(content)
                # Force plotly if display_type is explicitly set, otherwise auto-detect
                if display_type == "plotly":
                    result["display_type"] = "plotly"
                    result["data"] = data
                # Check if it's Plotly JSON (auto-detect)
                elif isinstance(data, dict) and 'data' in data and isinstance(data.get('data'), list):
                    result["display_type"] = "plotly"
                    result["data"] = data
                else:
                    result["display_type"] = "json"
                    result["data"] = data
                return result
            except json.JSONDecodeError:
                result["display_type"] = "text"
                result["data"] = content
                return result

    # PDF files
    if ext == '.pdf':
        b64, filename, mime = get_file_download_data(workspace_root, file_path)
        if b64:
            result["display_type"] = "pdf"
            result["data"] = b64
            result["mime_type"] = mime
            return result

    # Default: try to read as text
    content, is_text, error = read_file_content(workspace_root, file_path)
    if content:
        result["display_type"] = "text"
        result["data"] = content
        return result

    result["status"] = "error"
    result["error"] = error or "Could not read file"
    return result


def _process_csv_for_display(text: str, sep: str, title: Optional[str]) -> Dict[str, Any]:
    """A table from CSV text. ``pandas`` isn't a dependency, so without it the standard
    library reads the file and the values stay text; the table looks the same."""
    try:
        import pandas as pd
    except ImportError:
        pass
    else:
        return _process_dataframe_for_display(pd.read_csv(io.StringIO(text), sep=sep), title)

    import csv
    from html import escape

    rows = [r for r in csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=sep) if r]
    if not rows:
        raise ValueError("no columns to read")
    columns, body = rows[0], rows[1:]
    if any(len(r) > len(columns) for r in body):
        raise ValueError("a row has more values than the header")
    body = [r + [""] * (len(columns) - len(r)) for r in body]

    def html(shown: list) -> str:
        def line(cells: list, tag: str) -> str:
            return "<tr>" + "".join(f"<{tag}>{escape(c)}</{tag}>" for c in cells) + "</tr>"

        return ('<table border="1" class="dataframe dataframe-table"><thead>' + line(columns, "th")
                + "</thead><tbody>" + "".join(line(r, "td") for r in shown) + "</tbody></table>")

    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows([columns, *body])
    return {
        "type": "display_inline",
        "display_type": "dataframe",
        "title": title,
        "data": {"html": html(body), "records": [dict(zip(columns, r)) for r in body],
                 "columns": columns, "shape": [len(body), len(columns)]},
        "preview": {"html": html(body[:10]), "rows_shown": min(10, len(body)),
                    "total_rows": len(body), "columns": columns},
        "downloadable": True,
        "status": "success",
        "error": None,
        "csv": out.getvalue(),
    }


def _process_dataframe_for_display(df: Any, title: Optional[str]) -> Dict[str, Any]:
    """Process a pandas DataFrame for display."""
    result = {
        "type": "display_inline",
        "display_type": "dataframe",
        "title": title,
        "data": None,
        "preview": None,
        "downloadable": True,
        "status": "success",
        "error": None
    }

    # Create preview (first 10 rows)
    preview_df = df.head(10)
    result["preview"] = {
        "html": preview_df.to_html(index=False, classes="dataframe-table"),
        "rows_shown": len(preview_df),
        "total_rows": len(df),
        "columns": list(df.columns)
    }

    # Full data
    result["data"] = {
        "html": df.to_html(index=False, classes="dataframe-table"),
        "records": df.to_dict('records'),
        "columns": list(df.columns),
        "shape": list(df.shape)
    }

    # CSV for download
    result["csv"] = df.to_csv(index=False)

    return result


# =============================================================================
# BASH TOOL
# =============================================================================

def bash(command: str, timeout: int = 60) -> Dict[str, Any]:
    """Execute a bash command and return the output.

    Runs the command in the workspace directory. Use this for file operations,
    git commands, installing packages, or any shell operations.

    In virtual filesystem mode (Linux only), commands run in a bubblewrap sandbox
    with network disabled for security.

    Args:
        command: The bash command to execute
        timeout: Maximum time in seconds to wait for the command (default: 60)

    Returns:
        Dictionary containing:
        - stdout: Standard output from the command
        - stderr: Standard error output
        - return_code: Exit code (0 typically means success)
        - status: "success" or "error"

    Examples:
        # List files
        bash("ls -la")

        # Check git status
        bash("git status")

        # Install a package
        bash("pip install pandas")

        # Run a script
        bash("python script.py")
    """
    # In virtual filesystem mode, use sandboxed execution
    if VIRTUAL_FS:
        return _bash_sandboxed(command, timeout)

    try:
        # Read the workspace dynamically from config (not the import-bound copy),
        # so CoworkApp's resolved --workspace/toml/Python value is honored — not
        # just whatever the env was at import time. (gh #44)
        from . import config as cfg

        result = subprocess.run(
            command,
            shell=True,
            cwd=str(cfg.WORKSPACE_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout
        )

        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "return_code": result.returncode,
            "status": "success" if result.returncode == 0 else "error"
        }

    except subprocess.TimeoutExpired:
        return {
            "stdout": "",
            "stderr": f"Command timed out after {timeout} seconds",
            "return_code": -1,
            "status": "error"
        }
    except Exception as e:
        return {
            "stdout": "",
            "stderr": str(e),
            "return_code": -1,
            "status": "error"
        }


def _bash_sandboxed(command: str, timeout: int = 60) -> Dict[str, Any]:
    """Execute bash command in sandboxed environment for virtual FS mode.

    Uses bubblewrap (Linux) for sandboxing with:
    - No network access
    - Isolated PID namespace
    - Read-only system directories
    - Writable workspace directory synced with VirtualFilesystem
    """
    from .sandbox import get_executor_for_session, get_available_sandbox
    from .virtual_fs import get_session_manager

    # Get current session context
    session_id = get_tool_session_context()
    if not session_id:
        return {
            "stdout": "",
            "stderr": "No session context available for sandboxed execution",
            "return_code": 1,
            "status": "error"
        }

    # Check if sandbox is available
    sandbox = get_available_sandbox()
    if sandbox is None:
        return {
            "stdout": "",
            "stderr": "Bash commands require bubblewrap (bwrap) or Docker in virtual filesystem mode. "
                      "Install bubblewrap: apt-get install bubblewrap",
            "return_code": 1,
            "status": "error"
        }

    # Get the virtual filesystem for this session
    fs = get_session_manager().get_filesystem(session_id)
    if fs is None:
        return {
            "stdout": "",
            "stderr": "Session filesystem not found",
            "return_code": 1,
            "status": "error"
        }

    # Get or create executor for this session
    executor = get_executor_for_session(session_id, fs)

    # Execute command in sandbox
    return executor.execute(command, timeout=timeout)


# Add a think tool
def think_tool(reflection: str) -> str:
    """A tool to reflect on your actions and reasoning.

    This tool allows you to pause and think about your next steps,
    evaluate your current state, or reconsider your approach. Use 
    this tool to generate internal reflections that the user can see.

    Args:
        reflection: The reflection text
    Returns:
        str: The recorded reflection
    """
    return reflection
