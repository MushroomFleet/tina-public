#!/usr/bin/env python3
"""TINA — There Is No App (Python port).

Single-file, stdlib-only Python 3.10+ port of TINA/TINA.psm1, for machines
without PowerShell. Same behaviour, same JSONL log schema, same relay
lifecycle. Use it as a library (``import tina``) or from bash through the CLI
(``bin/tina`` or ``python3 TINA/tina.py``).

See USER-GUIDE.md for how to use TINA and relay/RELAY.md for how new
functions get added. Functions accumulate here via the lifecycle: ad hoc
script -> skill -> baked function. Do not add functions that skipped the
lifecycle, except the bootstrap infrastructure this scaffold already
contains.

PowerShell -> Python name map (the PowerShell module is kept alongside):

    Get-TINAInfo                 get_info
    Get-TINALogRoot              get_log_root
    Set-TINALogRoot              set_log_root
    Write-TINALog                write_log
    Get-TINALog                  get_log
    Invoke-TINAProcess           invoke_process
    Invoke-TINAPipeline          invoke_pipeline
    Format-TINAPipelineReport    format_pipeline_report
    Start-TINAJob                start_job
    Wait-TINAJob                 wait_jobs
    New-TINASkillScaffold        new_skill_scaffold
    Register-TINABakedFunction   register_baked_function
    Get-TINAProvenance           get_provenance
    Update-TINAUserGuidance      update_user_guidance

Every public function has a full docstring: ``help(tina.invoke_process)``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import multiprocessing
import multiprocessing.connection
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import warnings
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date as _date
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

try:  # POSIX cross-process lock
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:  # Windows cross-process lock
    import msvcrt
except ImportError:
    msvcrt = None

__all__ = [
    'get_info',
    'write_log',
    'get_log',
    'get_log_root',
    'set_log_root',
    'invoke_process',
    'invoke_pipeline',
    'format_pipeline_report',
    'start_job',
    'wait_jobs',
    'new_skill_scaffold',
    'register_baked_function',
    'get_provenance',
    'update_user_guidance',
]

# ============================================================================
# Module state
# ============================================================================

VERSION = '0.1.0'
MODULE_ROOT = Path(__file__).resolve().parent
_log_root: Path = MODULE_ROOT / 'logs'

for _d in (_log_root, MODULE_ROOT / 'skills-source'):
    _d.mkdir(parents=True, exist_ok=True)

STATUSES = ('started', 'succeeded', 'failed', 'retried', 'skipped')


class TINAError(Exception):
    """Raised by TINA's documented fail-fast exceptions."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    # ISO-8601 UTC, ...THH:MM:SS.ffffffZ. (.NET's 'o' has 7 fractional
    # digits; Python has microseconds, so 6. Both parse as the same instant.)
    return dt.strftime('%Y-%m-%dT%H:%M:%S.%fZ')


# ============================================================================
# Introspection
# ============================================================================

def get_info() -> dict:
    """Return a structured snapshot of the TINA module.

    The orientation call for a fresh session: version, module root, current
    log root, and the exported function inventory. Pure getter — writes no
    log events.

    Example:
        >>> tina.get_info()['exported_functions']
    """
    return {
        'version': VERSION,
        'module_root': str(MODULE_ROOT),
        'log_root': str(_log_root),
        'exported_functions': sorted(__all__),
    }


# ============================================================================
# Logging
# ============================================================================

_SECRET_PATTERN = re.compile(
    r'(?i)(token|secret|password|passwd|pwd|api[-_]?key|credential|bearer|auth)')
_MAX_PARAM_LEN = 500
_LOCK_FILE = '.tina-log.lock'
_log_thread_lock = threading.Lock()


def get_log_root() -> str:
    """Return the directory TINA writes JSONL logs to.

    Example:
        >>> tina.get_log_root()
    """
    return str(_log_root)


def set_log_root(path: str | os.PathLike) -> str:
    """Redirect TINA logging to a different directory.

    Creates the directory if needed. Used by tests to log into a temp
    directory, and available if logs ever need to live elsewhere.

    Args:
        path: Target directory for JSONL log files.

    Returns:
        The resolved log root.

    Example:
        >>> tina.set_log_root(tmpdir)
    """
    global _log_root
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    _log_root = p.resolve()
    return str(_log_root)


def _sanitize(parameters: dict) -> dict:
    """Private. Redact secret-shaped keys, stringify and truncate values."""
    out: dict[str, str] = {}
    for key, value in parameters.items():
        key = str(key)
        if _SECRET_PATTERN.search(key):
            out[key] = '[REDACTED]'
            continue
        if value is None:
            text = ''
        elif isinstance(value, str):
            text = value
        elif isinstance(value, (dict, list, tuple)):
            text = json.dumps(value, separators=(',', ':'), default=str, ensure_ascii=False)
        else:
            text = str(value)
        if len(text) > _MAX_PARAM_LEN:
            text = text[:_MAX_PARAM_LEN] + '…[truncated]'
        out[key] = text
    return out


_REDACTED = '[REDACTED]'
_KV_ARG = re.compile(r'^(-{0,2}[A-Za-z0-9_.-]+)=(.*)$', re.DOTALL)
_ARG_VALUE_PATTERNS = (
    # Authorization-style headers: "Authorization: Bearer x", "X-Api-Key: x"
    (re.compile(r'(?i)\b((?:proxy-)?authorization|x-api-key|api-key|private-token)\s*:\s*\S.*'),
     lambda m: f'{m.group(1)}: {_REDACTED}'),
    # Bare scheme tokens: "Bearer x", "Basic x", "token x"
    (re.compile(r'(?i)\b(bearer|basic|token)\s+\S+'), lambda m: f'{m.group(1)} {_REDACTED}'),
    # URL userinfo: https://user:pass@host
    (re.compile(r'([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@'), lambda m: f'{m.group(1)}{_REDACTED}@'),
)


def _redact_args(args: Sequence[str]) -> list[str]:
    """Private. Mask secret-shaped VALUES inside an argv before it is logged.

    Parameter-name redaction (_sanitize) cannot see a token passed as an
    argument to the orchestrated tool, so this masks: the value after a
    secret-named flag (--token X, --password X), secret-named key=value
    pairs (--api-key=X, GITHUB_TOKEN=X), Authorization-style header values,
    Bearer/Basic/token schemes, and userinfo in URLs. Over-redaction (e.g.
    git's --author) is the accepted cost. Only the log is masked; the real
    process gets the real arguments.
    """
    out: list[str] = []
    mask_next = False
    for arg in args:
        if mask_next:
            out.append(_REDACTED)
            mask_next = False
            continue
        kv = _KV_ARG.match(arg)
        if kv and _SECRET_PATTERN.search(kv.group(1)):
            out.append(f'{kv.group(1)}={_REDACTED}')
            continue
        if arg.startswith('-') and not kv and _SECRET_PATTERN.search(arg):
            out.append(arg)
            mask_next = True
            continue
        for pattern, repl in _ARG_VALUE_PATTERNS:
            arg = pattern.sub(repl, arg)
        out.append(arg)
    return out


def _round_ms(value: float) -> float:
    # Round half away from zero to 2 places, like [math]::Round(x, 2, AwayFromZero).
    return float(Decimal(repr(float(value))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


@contextlib.contextmanager
def _log_lock(root: Path, timeout: float = 5.0):
    """Private. Serialize log writes across threads AND processes.

    Yields True when the lock is held, False when it could not be acquired
    within `timeout` seconds (the caller drops the event).
    """
    deadline = time.monotonic() + timeout
    if not _log_thread_lock.acquire(timeout=timeout):
        yield False
        return
    try:
        if fcntl is None and msvcrt is None:  # pragma: no cover
            yield True
            return
        fd = os.open(root / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        got = False
        try:
            while True:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:  # pragma: no cover - Windows
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    got = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.005)
            yield got
        finally:
            if got:
                with contextlib.suppress(OSError):
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    else:  # pragma: no cover - Windows
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            os.close(fd)
    finally:
        _log_thread_lock.release()


def write_log(function: str, status: str, parameters: dict | None = None,
              duration_ms: float | None = None, error_message: str | None = None,
              data: dict | None = None) -> None:
    """Append one structured JSONL event to today's TINA log file.

    The logging backbone of TINA. Serialized across threads (a lock) and
    processes (an exclusive flock on <log_root>/.tina-log.lock). Secret-shaped
    parameter names are redacted before hitting disk. Never raises on write
    failure — logging must not break orchestration; a dropped event becomes
    a warning.

    Event schema (one JSON object per line, file <log_root>/YYYY-MM-DD.jsonl,
    UTC date): timestamp, function, status, and optionally parameters,
    duration_ms, error, data.

    Args:
        function: Name of the TINA function emitting the event.
        status: started | succeeded | failed | retried | skipped.
        parameters: Invocation parameters; sanitized (redacted, stringified,
            truncated to 500 chars) before writing.
        duration_ms: Elapsed milliseconds, for terminal events.
        error_message: Error text, for failed/retried events.
        data: Extra structured fields (exit codes, counts, etc.).

    Raises:
        ValueError: `status` is not one of the five statuses (a programming
            error, not a write failure).

    Example:
        >>> tina.write_log('invoke_process', 'started', parameters={'file_path': 'gh'})
    """
    if status not in STATUSES:
        raise ValueError(f"write_log: status must be one of {STATUSES}, got {status!r}")

    try:
        now = _utcnow()
        event: dict[str, Any] = {'timestamp': _iso(now), 'function': function, 'status': status}
        if parameters is not None:
            event['parameters'] = _sanitize(parameters)
        if duration_ms is not None:
            event['duration_ms'] = _round_ms(duration_ms)
        if error_message:
            event['error'] = error_message
        if data is not None:
            event['data'] = data
        line = json.dumps(event, separators=(',', ':'), default=str, ensure_ascii=False)
        root = _log_root
        root.mkdir(parents=True, exist_ok=True)
        file = root / (now.strftime('%Y-%m-%d') + '.jsonl')
        with _log_lock(root) as acquired:
            if not acquired:
                warnings.warn(f'write_log: could not acquire log lock within 5s; event dropped: {line}')
                return
            # 0600: argv and errors can still carry sensitive text the
            # redaction did not recognise; keep the log owner-readable only.
            fd = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with open(fd, 'a', encoding='utf-8', closefd=True) as fh:
                fh.write(line + '\n')
    except Exception as exc:  # never break the work being observed
        warnings.warn(f'write_log: write failed ({exc}); event dropped.')


def get_log(date: _date | datetime | str | None = None, function: str | None = None,
            status: str | None = None, last: int | None = None) -> list[dict]:
    """Read TINA JSONL log events back as dicts.

    Reads the log file for the given UTC date (default: today) and applies
    optional filters. A missing file yields an empty list. Malformed lines
    are skipped with a warning.

    Args:
        date: UTC date whose log file to read (date, datetime, or
            'YYYY-MM-DD'). Defaults to today.
        function: Only events from this TINA function.
        status: Only events with this status.
        last: Return only the last N matching events.

    Example:
        >>> tina.get_log(function='invoke_process', status='failed', last=10)
    """
    if status is not None and status not in STATUSES:
        raise ValueError(f"get_log: status must be one of {STATUSES}, got {status!r}")
    if date is None:
        day = _utcnow().strftime('%Y-%m-%d')
    elif isinstance(date, str):
        day = date
    else:
        day = date.strftime('%Y-%m-%d')
    file = _log_root / f'{day}.jsonl'
    if not file.exists():
        return []

    events: list[dict] = []
    # split('\n'), NOT splitlines(): JSON keeps U+2028/U+2029/U+0085 raw, and
    # splitlines() would cut an event in two at them.
    with open(file, encoding='utf-8', newline='') as fh:
        raw_lines = fh.read().split('\n')
    for line in (ln.rstrip('\r') for ln in raw_lines):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            warnings.warn(f'get_log: skipping malformed line: {line}')
    if function:
        events = [e for e in events if e.get('function') == function]
    if status:
        events = [e for e in events if e.get('status') == status]
    if last:
        events = events[-last:]
    return events


# ============================================================================
# Process
# ============================================================================

@dataclass
class ProcessResult:
    """Result object of invoke_process (fail-soft: check `succeeded`)."""
    file_path: str
    argument_list: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    succeeded: bool
    attempts: int
    duration_ms: float
    started_at: datetime
    finished_at: datetime


def _as_list(value: Any) -> list:
    """Private. A scalar becomes a one-element list, like PowerShell's [T[]]."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, int)):
        return [value]
    return list(value)


def _kill_tree(proc: subprocess.Popen) -> None:
    """Private. Kill a process and every descendant in its group."""
    try:
        if os.name == 'posix':
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    with contextlib.suppress(Exception):
        proc.kill()


def _run_once(resolved: str, args: Sequence[str], cwd: str | None, timeout: float,
              ok_codes: Sequence[int]) -> dict:
    """Private. One attempt: start, capture, wait, kill the tree on timeout."""
    kwargs: dict[str, Any] = {}
    if os.name == 'posix':
        kwargs['start_new_session'] = True   # own process group -> killpg kills the tree
    else:  # pragma: no cover - Windows
        kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen([resolved, *args], cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding='utf-8',
                            errors='replace', **kwargs)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException as exc:
        if not isinstance(exc, subprocess.TimeoutExpired):
            # Ctrl-C, SIGTERM (raised as SystemExit by TINA's handlers), etc.:
            # the child is in its own session, so nothing else would reach it.
            _kill_tree(proc)
            with contextlib.suppress(Exception):
                proc.communicate(timeout=5)
            raise
        timed_out = True
        _kill_tree(proc)
        try:
            # A descendant that escaped the group could still hold the pipes.
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdout, proc.stderr):
                with contextlib.suppress(Exception):
                    stream.close()
            proc.wait()
            out, err = '', ''
    exit_code = None if timed_out else proc.returncode
    return {
        'exit_code': exit_code,
        'stdout': out or '',
        'stderr': err or '',
        'timed_out': timed_out,
        'succeeded': (not timed_out) and exit_code in ok_codes,
    }


def invoke_process(file_path: str, argument_list: Sequence[str] = (), *,
                   working_directory: str | os.PathLike | None = None,
                   timeout_seconds: float = 300, retry_count: int = 0,
                   retry_delay_seconds: float = 2, success_exit_codes: Iterable[int] = (0,),
                   throw_on_failure: bool = False) -> ProcessResult:
    """Run an external CLI tool with capture, timeout, retry/backoff, and
    structured logging.

    TINA's single choke point for external processes. No shell is involved:
    arguments are passed as-is, never re-quoted. Fail-soft: returns a
    ProcessResult with succeeded=False rather than raising, unless
    throw_on_failure is set. Documented fail-fast exception: a missing
    executable raises TINAError immediately — nothing to retry.

    On timeout the whole process tree is killed (the child runs in its own
    process group) and exit_code is None.

    Args:
        file_path: Executable name (resolved on PATH) or path.
        argument_list: Arguments as a sequence.
        working_directory: Working directory. Defaults to the current one.
        timeout_seconds: Wall-clock limit per attempt, 1..86400. Default 300.
        retry_count: Extra attempts after a failure, 0..10. Default 0.
        retry_delay_seconds: Base backoff delay, doubling each retry,
            0.1..3600. Default 2.
        success_exit_codes: Exit codes treated as success. Default (0,).
        throw_on_failure: Raise TINAError after the final failed attempt
            instead of returning fail-soft.

    Returns:
        ProcessResult(file_path, argument_list, exit_code, stdout, stderr,
        timed_out, succeeded, attempts, duration_ms, started_at, finished_at).

    Examples:
        >>> r = tina.invoke_process('gh', ['pr', 'list', '--json', 'number'])
        >>> r.succeeded, r.stdout
        >>> tina.invoke_process('docker', ['pull', 'alpine'], retry_count=3, retry_delay_seconds=5)
    """
    if not 1 <= timeout_seconds <= 86400:
        raise ValueError('invoke_process: timeout_seconds must be within 1..86400')
    if not 0 <= retry_count <= 10:
        raise ValueError('invoke_process: retry_count must be within 0..10')
    if not 0.1 <= retry_delay_seconds <= 3600:
        raise ValueError('invoke_process: retry_delay_seconds must be within 0.1..3600')
    args = [str(a) for a in _as_list(argument_list)]
    ok_codes = tuple(int(c) for c in _as_list(success_exit_codes))
    cwd = str(working_directory) if working_directory is not None else os.getcwd()

    log_params = {
        'file_path': file_path,
        'argument_list': ' '.join(_redact_args(args)),
        'timeout_seconds': timeout_seconds,
        'retry_count': retry_count,
    }

    resolved = shutil.which(file_path)
    if not resolved:
        write_log('invoke_process', 'failed', parameters=log_params,
                  error_message=f'Executable not found: {file_path}')
        raise TINAError(f"invoke_process: executable '{file_path}' not found on PATH. "
                        '(Deliberate fail-fast — nothing to retry.)')
    # which() returns a relative path unchanged; Popen(cwd=...) would then
    # resolve it against working_directory instead of where it was found.
    resolved = os.path.abspath(resolved)

    write_log('invoke_process', 'started', parameters=log_params)
    started_at = _utcnow()
    t0 = time.perf_counter()

    attempts = 0
    try:
        while True:
            attempts += 1
            attempt = _run_once(resolved, args, cwd, timeout_seconds, ok_codes)
            if attempt['succeeded'] or attempts > retry_count:
                break
            reason = (f'timed out after {timeout_seconds}s' if attempt['timed_out']
                      else f"exit code {attempt['exit_code']}")
            write_log('invoke_process', 'retried', parameters=log_params,
                      error_message=reason, data={'attempt': attempts})
            time.sleep(retry_delay_seconds * 2 ** (attempts - 1))
    except BaseException as exc:
        # Interrupted, or the process could not start (e.g. a missing
        # working_directory): still leave a terminal event, then re-raise.
        write_log('invoke_process', 'failed', parameters=log_params,
                  duration_ms=(time.perf_counter() - t0) * 1000.0,
                  error_message=f'{type(exc).__name__}: {exc}' if str(exc) else type(exc).__name__,
                  data={'attempts': attempts})
        raise

    result = ProcessResult(
        file_path=file_path, argument_list=args, exit_code=attempt['exit_code'],
        stdout=attempt['stdout'], stderr=attempt['stderr'], timed_out=attempt['timed_out'],
        succeeded=attempt['succeeded'], attempts=attempts,
        duration_ms=(time.perf_counter() - t0) * 1000.0,
        started_at=started_at, finished_at=_utcnow())

    err = None
    if not result.succeeded:
        err = 'timed out' if result.timed_out else f'exit code {result.exit_code}'
    write_log('invoke_process', 'succeeded' if result.succeeded else 'failed',
              parameters=log_params, duration_ms=result.duration_ms, error_message=err,
              data={'exit_code': result.exit_code, 'attempts': attempts,
                    'timed_out': result.timed_out})

    if not result.succeeded and throw_on_failure:
        raise TINAError(f"invoke_process: '{file_path}' failed after {attempts} attempt(s): "
                        f'{result.stderr}')
    return result


# ============================================================================
# Pipeline
# ============================================================================

@dataclass
class StepResult:
    """One step's outcome inside a PipelineReport."""
    name: str
    status: str          # succeeded | failed | skipped | not_run
    attempts: int
    duration_ms: float
    error: str | None
    output: Any


@dataclass
class PipelineReport:
    """End-of-run report returned by invoke_pipeline."""
    pipeline_name: str
    succeeded: bool
    started_at: datetime
    finished_at: datetime
    duration_ms: float
    steps: list[StepResult]
    succeeded_count: int
    failed_count: int
    skipped_count: int
    not_run_count: int
    retried_count: int


def invoke_pipeline(steps: Sequence[dict], name: str = 'pipeline') -> PipelineReport:
    """Run a sequence of named steps fail-soft and return an end-of-run report.

    TINA's error philosophy made executable: steps retry with backoff,
    failures don't halt the run (unless a step is marked critical — the
    documented fail-fast exception: every later step is reported 'not_run'),
    skipped work is recorded, and the returned report states exactly what
    succeeded, failed, retried, and was skipped. The report's `succeeded` is
    True when no step failed (skipped/not_run steps don't count as failures
    on their own).

    Args:
        steps: Ordered list of step dicts. Each needs a unique `name`
            (case-insensitive) and exactly one of:
              run        - a callable taking no arguments; its return value
                           becomes the step output; raising = failure.
              file_path  - an external CLI, delegated to invoke_process.
            Optional per step: argument_list, timeout_seconds,
            success_exit_codes (process steps), retry_count,
            retry_delay_seconds (default 2.0), critical, skip.
            Retries are handled here, per step, not by invoke_process.
        name: Pipeline name used in logs and the report.

    Raises:
        ValueError: A malformed step list (empty, missing/duplicate name, not
            exactly one of run/file_path) — rejected before anything runs.

    Example:
        >>> report = tina.invoke_pipeline(name='release', steps=[
        ...     {'name': 'tests', 'file_path': 'python3', 'argument_list': ['-m', 'unittest'], 'critical': True},
        ...     {'name': 'build', 'file_path': 'make', 'retry_count': 1},
        ...     {'name': 'notify', 'run': lambda: 'done'},
        ... ])
        >>> print(tina.format_pipeline_report(report))
    """
    # --- Validation (fail-fast: malformed definitions are programming errors) ---
    if not steps:
        raise ValueError('invoke_pipeline: steps is empty; nothing to orchestrate.')
    seen: set[str] = set()
    for s in steps:
        sname = s.get('name')
        if not isinstance(sname, str) or not sname.strip():
            raise ValueError('invoke_pipeline: every step needs a non-empty name.')
        if sname.casefold() in seen:
            raise ValueError(f"invoke_pipeline: duplicate step name '{sname}'.")
        seen.add(sname.casefold())
        has_run = callable(s.get('run'))
        fp = s.get('file_path')
        has_file = isinstance(fp, str) and bool(fp.strip())
        if has_run == has_file:
            raise ValueError(f"invoke_pipeline: step '{sname}' must define exactly one of "
                             'run (callable) or file_path.')

    write_log('invoke_pipeline', 'started', parameters={'name': name, 'step_count': len(steps)})
    started_at = _utcnow()
    t0 = time.perf_counter()

    results: list[StepResult] = []
    total_retries = 0
    abort = False

    for s in steps:
        if abort:
            results.append(StepResult(s['name'], 'not_run', 0, 0.0, None, None))
            continue
        if s.get('skip'):
            write_log('invoke_pipeline', 'skipped', parameters={'name': name, 'step': s['name']})
            results.append(StepResult(s['name'], 'skipped', 0, 0.0, None, None))
            continue

        retry_count = int(s.get('retry_count', 0))
        retry_delay = float(s.get('retry_delay_seconds', 2.0))
        critical = bool(s.get('critical'))

        st0 = time.perf_counter()
        attempts = 0
        step_error: str | None = None
        output: Any = None
        succeeded = False

        while True:
            attempts += 1
            step_error = None
            try:
                if callable(s.get('run')):
                    output = s['run']()
                    succeeded = True
                else:
                    proc_kwargs: dict[str, Any] = {}
                    if 'timeout_seconds' in s:
                        proc_kwargs['timeout_seconds'] = s['timeout_seconds']
                    if 'success_exit_codes' in s:
                        proc_kwargs['success_exit_codes'] = s['success_exit_codes']
                    output = invoke_process(s['file_path'], s.get('argument_list', ()),
                                            **proc_kwargs)
                    succeeded = output.succeeded
                    if not succeeded:
                        step_error = ('timed out' if output.timed_out
                                      else f'exit code {output.exit_code}')
            except Exception as exc:
                succeeded = False
                step_error = str(exc) or type(exc).__name__

            if succeeded or attempts > retry_count:
                break

            total_retries += 1
            write_log('invoke_pipeline', 'retried', parameters={'name': name, 'step': s['name']},
                      error_message=step_error, data={'attempt': attempts})
            time.sleep(retry_delay * 2 ** (attempts - 1))

        results.append(StepResult(
            name=s['name'], status='succeeded' if succeeded else 'failed',
            attempts=attempts, duration_ms=(time.perf_counter() - st0) * 1000.0,
            error=None if succeeded else step_error, output=output))

        if not succeeded and critical:
            abort = True   # documented fail-fast exception: remaining steps are meaningless

    counts = {k: sum(1 for r in results if r.status == k)
              for k in ('succeeded', 'failed', 'skipped', 'not_run')}
    report = PipelineReport(
        pipeline_name=name, succeeded=counts['failed'] == 0, started_at=started_at,
        finished_at=_utcnow(), duration_ms=(time.perf_counter() - t0) * 1000.0,
        steps=results, succeeded_count=counts['succeeded'], failed_count=counts['failed'],
        skipped_count=counts['skipped'], not_run_count=counts['not_run'],
        retried_count=total_retries)

    write_log('invoke_pipeline', 'succeeded' if report.succeeded else 'failed',
              parameters={'name': name}, duration_ms=report.duration_ms,
              data={**counts, 'retried': total_retries})
    return report


def format_pipeline_report(report: PipelineReport) -> str:
    """Render an invoke_pipeline report as human-readable text.

    Presentation only — the report object stays the machine-facing truth.

    Args:
        report: The PipelineReport returned by invoke_pipeline.

    Example:
        >>> print(tina.format_pipeline_report(tina.invoke_pipeline(steps)))
    """
    icon = {'succeeded': '✔', 'failed': '✖', 'skipped': '⊘', 'not_run': '·'}
    overall = 'SUCCEEDED' if report.succeeded else 'FAILED'
    lines = [
        f"Pipeline '{report.pipeline_name}' {overall} in {round(report.duration_ms)}ms",
        f'  {report.succeeded_count} succeeded, {report.failed_count} failed, '
        f'{report.skipped_count} skipped, {report.not_run_count} not run, '
        f'{report.retried_count} retries',
    ]
    for s in report.steps:
        line = (f'  {icon.get(s.status, "?")} {s.name} [{s.status}] '
                f'{round(s.duration_ms)}ms, {s.attempts} attempt(s)')
        if s.error:
            line += f' — {s.error}'
        lines.append(line)
    return os.linesep.join(lines)


# ============================================================================
# Jobs
# ============================================================================

@dataclass(eq=False)
class Job:
    """Handle for a background job started by start_job."""
    name: str
    process: Any                      # multiprocessing.Process
    conn: Any                         # parent end of the result pipe
    started_at: float                 # time.monotonic()
    finished_at: float | None = None
    outcome: tuple | None = None      # ('ok', value) | ('err', message) once received
    elapsed_ms: float | None = None   # measured inside the job, start to return
    stopped: bool = False

    @property
    def pid(self) -> int | None:
        return self.process.pid

    @property
    def is_running(self) -> bool:
        """True while the job holds its name (any non-terminal state)."""
        return self.process.exitcode is None


@dataclass
class JobResult:
    """One job's outcome inside a JobsReport."""
    name: str
    status: str          # succeeded | failed | timeout
    output: Any
    error: str | None
    duration_ms: float


@dataclass
class JobsReport:
    """Report returned by wait_jobs."""
    succeeded: bool
    duration_ms: float
    jobs: list[JobResult]
    succeeded_count: int
    failed_count: int
    timeout_count: int


_jobs: list[Job] = []
_jobs_lock = threading.Lock()


def _reinit_locks_in_child() -> None:
    # A forked child must not inherit a lock some other parent thread held.
    global _log_thread_lock, _jobs_lock, _jobs
    _log_thread_lock = threading.Lock()
    _jobs_lock = threading.Lock()
    _jobs = []


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reinit_locks_in_child)


def _mp_context():
    # 'fork' lets lambdas/closures run as jobs. It is the platform default on
    # Linux; macOS defaults to 'spawn' because fork is unsafe alongside some
    # system frameworks, so TINA follows the platform there (and on Windows).
    methods = multiprocessing.get_all_start_methods()
    if 'fork' in methods and sys.platform != 'darwin':
        return multiprocessing.get_context('fork')
    return multiprocessing.get_context('spawn')


def _raise_exit(signum, _frame):
    raise SystemExit(128 + signum)


def _job_entry(conn, fn, args, kwargs) -> None:
    """Private. Runs inside the job's process."""
    if os.name == 'posix':
        with contextlib.suppress(OSError):
            os.setsid()   # own process group, so a stop reaches the job's tree
        # A stop starts with SIGTERM. Turning it into SystemExit lets cleanup
        # run first — notably invoke_process killing its own child tree,
        # which lives in a separate group the job-group kill cannot reach.
        signal.signal(signal.SIGTERM, _raise_exit)
    t0 = time.perf_counter()
    try:
        try:
            value = fn(*args, **kwargs)
            kind, payload = 'ok', value
        except BaseException as exc:  # report, never crash silently
            kind, payload = 'err', str(exc) or type(exc).__name__
        elapsed = (time.perf_counter() - t0) * 1000.0
        try:
            conn.send((kind, payload, elapsed))
        except Exception as exc:
            conn.send(('err', f'job result could not be sent back (not picklable?): {exc}',
                       elapsed))
    finally:
        conn.close()


def start_job(name: str, fn: Callable, args: Sequence = (), kwargs: dict | None = None) -> Job:
    """Start a named TINA background job in its own process.

    Runs `fn(*args, **kwargs)` in a separate process, so a job that
    outlives wait_jobs' timeout can genuinely be stopped (Python threads
    cannot be). The job's return value becomes its output; raising makes it
    'failed'. The name is held while the job is in any non-terminal state;
    the check-and-start is atomic, so a duplicate submitted while the first
    is still starting is refused too.

    Callable constraint: on Linux and other non-macOS POSIX systems jobs
    start with 'fork', so lambdas and closures work and the job sees a copy
    of the parent's state (including TINA's log root). On macOS and Windows
    'spawn' is used and `fn`, its arguments and its return value must be
    picklable (module-level functions). The return value must always be
    picklable (it crosses a pipe).

    Stopping (see wait_jobs) sends SIGTERM to the job's process group,
    which the job turns into SystemExit — so an invoke_process call inside
    the job kills its own child tree on the way out — then SIGKILLs what is
    left after 1 s. A job that blocks or ignores SystemExit can still leave
    invoke_process children behind; jobs cannot start jobs (they are
    daemonic processes).

    Args:
        name: Short job name, unique among currently running TINA jobs.
        fn: Work to run in the background.
        args: Positional arguments for fn.
        kwargs: Keyword arguments for fn.

    Raises:
        TINAError: A job with this name is still running.

    Example:
        >>> j = tina.start_job('pull-web', tina.invoke_process, args=('git', ['-C', '/src/web', 'pull']))
    """
    ctx = _mp_context()
    with _jobs_lock:
        existing = next((j for j in _jobs if j.name == name and j.is_running), None)
        if existing:
            raise TINAError(f"start_job: a job named '{name}' is already running "
                            f'(pid {existing.pid}).')
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_job_entry, args=(child_conn, fn, tuple(args), kwargs or {}),
                           name=f'TINA:{name}', daemon=True)
        with warnings.catch_warnings():
            # 3.12+ warns about fork() with threads alive; TINA re-inits its
            # own locks in the child (os.register_at_fork) to stay safe.
            warnings.simplefilter('ignore', DeprecationWarning)
            proc.start()
        child_conn.close()
        job = Job(name=name, process=proc, conn=parent_conn, started_at=time.monotonic())
        _jobs.append(job)

    write_log('start_job', 'started', parameters={'name': name},
              data={'job_id': proc.pid, 'kind': 'process'})
    return job


def _stop_jobs(jobs: Sequence[Job], grace: float = 1.0) -> None:
    """Private. SIGTERM each job's process group, allow `grace` seconds for
    cleanup, then SIGKILL whatever is left of the group."""
    live = [j for j in jobs if j.process.exitcode is None]
    if os.name == 'posix':
        for j in live:
            with contextlib.suppress(OSError):
                os.killpg(j.process.pid, signal.SIGTERM)
        end = time.monotonic() + grace
        for j in live:
            j.process.join(max(0.0, end - time.monotonic()))
        for j in live:
            with contextlib.suppress(OSError):
                os.killpg(j.process.pid, signal.SIGKILL)   # stragglers in the group
    for j in live:
        with contextlib.suppress(Exception):
            j.process.kill()
        j.process.join(5)


def _collect_outcome(job: Job, deadline: float) -> None:
    """Private. The job's pipe or process sentinel is ready: record its outcome."""
    try:
        if job.conn.poll(0):
            kind, payload, elapsed = job.conn.recv()
            job.outcome, job.elapsed_ms = (kind, payload), elapsed
        else:
            raise EOFError
    except (EOFError, OSError):
        job.process.join(1)
        job.outcome = ('err', 'job process exited without a result '
                              f'(exit code {job.process.exitcode})')
    except Exception as exc:   # e.g. a result that pickles but will not unpickle
        job.outcome = ('err', f'job result could not be received: {exc}')
    job.finished_at = time.monotonic()
    job.process.join(max(0.1, min(5.0, deadline - time.monotonic())))


def wait_jobs(jobs: Job | Sequence[Job] | None = None, *, all_jobs: bool = False,
              timeout_seconds: float = 600, keep: bool = False) -> JobsReport:
    """Wait on TINA jobs, collect results fail-soft, and report.

    Bounded wait — `timeout_seconds` is ONE total deadline across all the
    jobs, not per job. Jobs still running at the deadline are stopped
    (SIGTERM to their process group, SIGKILL 1 s later) and reported as
    'timeout'. A job's duration_ms is measured inside the job. One job's
    failure never blocks collection of the rest. Collected jobs are removed
    from TINA's job table unless keep=True.

    Args:
        jobs: Job handle(s) returned by start_job.
        all_jobs: Collect every job in TINA's job table instead.
        timeout_seconds: Maximum total wait, 1..86400. Default 600.
        keep: Leave collected jobs in the job table (for re-inspection). A
            finished job never blocks reuse of its name.

    Returns:
        JobsReport(succeeded, duration_ms, jobs=[JobResult(name, status,
        output, error, duration_ms)], succeeded_count, failed_count,
        timeout_count). An empty selection is an empty, successful report.

    Example:
        >>> report = tina.wait_jobs(all_jobs=True, timeout_seconds=120)
        >>> [(j.name, j.status) for j in report.jobs]
    """
    if not 1 <= timeout_seconds <= 86400:
        raise ValueError('wait_jobs: timeout_seconds must be within 1..86400')
    if all_jobs:
        with _jobs_lock:
            collected = list(_jobs)
    elif jobs is None:
        raise ValueError('wait_jobs: pass jobs, or all_jobs=True.')
    else:
        collected = [jobs] if isinstance(jobs, Job) else list(jobs)

    t0 = time.perf_counter()
    deadline = time.monotonic() + timeout_seconds

    # Drain results as they arrive (before join: a large result would
    # otherwise block the child on a full pipe forever). Watch each job's
    # process sentinel too, so a job that died without writing is noticed
    # even if a stray copy of its pipe's write end is still open somewhere.
    pending = [j for j in collected if j.outcome is None]
    while pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        waitables: dict[Any, Job] = {}
        for j in pending:
            waitables[j.conn] = j
            waitables[j.process.sentinel] = j
        ready = multiprocessing.connection.wait(list(waitables), timeout=remaining)
        for obj in ready:
            job = waitables[obj]
            if job in pending:
                pending.remove(job)
                _collect_outcome(job, deadline)

    if pending:   # past the deadline
        _stop_jobs(pending)
        for job in pending:
            job.stopped = True
            job.finished_at = time.monotonic()

    results: list[JobResult] = []
    for job in collected:
        if job.stopped:
            status, output = 'timeout', None
            error = f'still running after {timeout_seconds}s; stopped'
        elif job.outcome and job.outcome[0] == 'ok':
            status, output, error = 'succeeded', job.outcome[1], None
        else:
            status, output = 'failed', None
            error = job.outcome[1] if job.outcome else 'no result'
        if job.elapsed_ms is not None:
            dur = job.elapsed_ms
        else:
            dur = ((job.finished_at - job.started_at) * 1000.0) if job.finished_at else 0.0
        if status != 'succeeded':
            write_log('wait_jobs', 'failed', parameters={'name': job.name}, error_message=error)
        results.append(JobResult(job.name, status, output, error, dur))

        if not keep:
            with contextlib.suppress(Exception):
                job.conn.close()
            with _jobs_lock:
                if job in _jobs:
                    _jobs.remove(job)

    counts = {k: sum(1 for r in results if r.status == k)
              for k in ('succeeded', 'failed', 'timeout')}
    report = JobsReport(
        succeeded=counts['failed'] == 0 and counts['timeout'] == 0,
        duration_ms=(time.perf_counter() - t0) * 1000.0, jobs=results,
        succeeded_count=counts['succeeded'], failed_count=counts['failed'],
        timeout_count=counts['timeout'])

    write_log('wait_jobs', 'succeeded' if report.succeeded else 'failed',
              duration_ms=report.duration_ms, data=counts)
    return report


# ============================================================================
# Relay
# ============================================================================

_REPO_ROOT = MODULE_ROOT.parent
_SKILL_NAME = re.compile(r'[a-z0-9][a-z0-9-]*')


def new_skill_scaffold(skill_name: str, script_path: str | os.PathLike, description: str,
                       relay_root: str | os.PathLike | None = None) -> dict:
    """Scaffold a lifecycle Stage 1 script into a Stage 2 skill folder.

    Creates relay/staging/<skill_name>/ containing a SKILL.md generated from
    relay/templates/SKILL-template.md and a scripts/ copy of the source
    script — ready for skill-creator to formalize and eval. Refuses to
    overwrite an existing staging folder (deliberate fail-fast: an
    in-progress draft must be deleted explicitly).

    Args:
        skill_name: Kebab-case skill name; becomes the staging folder name.
        script_path: Path to the proven ad hoc script to graduate.
        description: One-line description for the SKILL.md frontmatter.
        relay_root: The relay/ directory. Defaults to <repo>/relay. Override
            in tests.

    Returns:
        {'skill_name', 'path', 'skill_md', 'script'}.

    Raises:
        ValueError: skill_name is not kebab-case.
        TINAError: missing script, existing staging folder, missing template.

    Example:
        >>> tina.new_skill_scaffold('gh-pr-sweep', './sweep.py', 'Sweeps stale PRs via gh.')
    """
    if not _SKILL_NAME.fullmatch(skill_name or ''):
        raise ValueError(f"new_skill_scaffold: '{skill_name}' is not a kebab-case name "
                         '(^[a-z0-9][a-z0-9-]*$).')
    script = Path(script_path)
    root = Path(relay_root) if relay_root else _REPO_ROOT / 'relay'
    if not script.is_file():
        raise TINAError(f'new_skill_scaffold: script not found: {script}')
    target = root / 'staging' / skill_name
    if target.exists():
        raise TINAError(f"new_skill_scaffold: '{target}' already exists. "
                        'Delete it deliberately or choose another name.')
    template = root / 'templates' / 'SKILL-template.md'
    if not template.exists():
        raise TINAError(f'new_skill_scaffold: template missing: {template} '
                        '(expected at relay/templates/SKILL-template.md).')

    write_log('new_skill_scaffold', 'started',
              parameters={'skill_name': skill_name, 'script_path': str(script)})
    t0 = time.perf_counter()

    (target / 'scripts').mkdir(parents=True)
    dest_script = target / 'scripts' / script.name
    shutil.copy2(script, dest_script)

    skill_md = (template.read_text(encoding='utf-8-sig')
                .replace('{{SKILL_NAME}}', skill_name)
                .replace('{{DESCRIPTION}}', description)
                .replace('{{SCRIPT_FILE}}', script.name)
                .replace('{{DATE}}', _utcnow().strftime('%Y-%m-%d')))
    (target / 'SKILL.md').write_text(skill_md, encoding='utf-8')

    write_log('new_skill_scaffold', 'succeeded', parameters={'skill_name': skill_name},
              duration_ms=(time.perf_counter() - t0) * 1000.0)
    return {
        'skill_name': skill_name,
        'path': str(target),
        'skill_md': str(target / 'SKILL.md'),
        'script': str(dest_script),
    }


def register_baked_function(function_name: str, skill_path: str | os.PathLike,
                            eval_evidence_path: str | os.PathLike, notes: str = '',
                            destination_root: str | os.PathLike | None = None) -> dict:
    """Record provenance for a skill baked into tina.py (lifecycle 2 -> 3).

    The mechanical half of the relay's proof bar. Verifies the baked function
    is exported (listed in tina.__all__) and that eval evidence exists on
    disk, then copies the skill into TINA/skills-source/<function_name>/ and
    writes provenance.json. Raises on any missing precondition — deliberate
    fail-fast: no evidence, no bake. Re-registering overwrites the copy but
    preserves first_baked_at.

    Args:
        function_name: The exported TINA function the skill's logic became.
        skill_path: The skill folder (must contain SKILL.md) it was baked from.
        eval_evidence_path: skill-creator's eval loop output that cleared the gate.
        notes: Why this function exists; quirks; scope. Free text.
        destination_root: skills-source directory. Defaults to
            <module>/skills-source. Override in tests.

    Returns:
        The provenance record (dict).

    Example:
        >>> tina.register_baked_function('sweep_prs', './relay/staging/gh-pr-sweep',
        ...     './evals/gh-pr-sweep-run3.json', notes='Sweeps stale PRs.')
    """
    if function_name not in __all__ or not callable(globals().get(function_name)):
        raise TINAError(f"register_baked_function: '{function_name}' is not an exported TINA "
                        'function. Bake first, register second.')
    skill = Path(skill_path)
    evidence = Path(eval_evidence_path)
    if not (skill / 'SKILL.md').exists():
        raise TINAError(f"register_baked_function: '{skill}' has no SKILL.md — not a skill folder.")
    if not evidence.exists():
        raise TINAError(f"register_baked_function: eval evidence not found at '{evidence}'. "
                        'The formal eval loop is mandatory — no evidence, no bake.')

    write_log('register_baked_function', 'started',
              parameters={'function_name': function_name, 'skill_path': str(skill)})
    t0 = time.perf_counter()

    # Best-effort commit capture — dogfoods invoke_process.
    git_commit = 'unknown'
    try:
        g = invoke_process('git', ['rev-parse', 'HEAD'], working_directory=_REPO_ROOT,
                           timeout_seconds=30)
        if g.succeeded:
            git_commit = g.stdout.strip()
    except Exception:
        pass   # git absent: provenance must not block on VCS state

    dest = Path(destination_root) if destination_root else MODULE_ROOT / 'skills-source'
    dest = dest / function_name
    now = _iso(_utcnow())
    first_baked_at = now
    prov_path = dest / 'provenance.json'
    if prov_path.exists():
        with contextlib.suppress(Exception):
            first_baked_at = json.loads(prov_path.read_text(encoding='utf-8-sig'))['first_baked_at']

    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(skill, dest)

    provenance = {
        'function': function_name,
        'skill': skill.resolve().name,
        'skill_path_at_bake': str(skill.resolve()),
        'eval_evidence': str(evidence.resolve()),
        'first_baked_at': first_baked_at,
        'baked_at': now,
        'git_commit': git_commit,
        'notes': notes,
        'grounding_ref': 'relay/RELAY.md — Lifecycle Stage 2 -> 3',
    }
    prov_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + '\n',
                         encoding='utf-8')

    write_log('register_baked_function', 'succeeded', parameters={'function_name': function_name},
              duration_ms=(time.perf_counter() - t0) * 1000.0, data={'git_commit': git_commit})
    return provenance


def get_provenance(destination_root: str | os.PathLike | None = None) -> list[dict]:
    """List provenance records for every baked TINA function.

    Reads skills-source/*/provenance.json. Corrupt records are skipped with a
    warning. Functions without a record are bootstrap infrastructure (the
    scaffold itself); anything else missing a record is a lifecycle
    violation. Pure getter — does not log.

    Args:
        destination_root: skills-source directory. Defaults to
            <module>/skills-source.

    Example:
        >>> [(p['function'], p['skill'], p['baked_at']) for p in tina.get_provenance()]
    """
    root = Path(destination_root) if destination_root else MODULE_ROOT / 'skills-source'
    if not root.exists():
        return []
    records = []
    for file in sorted(root.rglob('provenance.json')):
        try:
            records.append(json.loads(file.read_text(encoding='utf-8-sig')))
        except (OSError, ValueError):
            warnings.warn(f'get_provenance: skipping corrupt record: {file}')
    return records


# ============================================================================
# Discovery
# ============================================================================

GUIDANCE_BEGIN = '<!-- TINA:BEGIN — managed by Update-TINAUserGuidance; edits inside are overwritten -->'
GUIDANCE_END = '<!-- TINA:END -->'


@dataclass
class GuidanceResult:
    """Result object of update_user_guidance."""
    path: str
    block: str
    graduated_count: int
    created: bool
    updated: bool
    preview: bool


def update_user_guidance(path: str | os.PathLike | None = None,
                         preview: bool = False) -> GuidanceResult:
    """Create or refresh TINA's managed block in the user-level CLAUDE.md.

    Makes TINA discoverable to Claude Code sessions in ANY project, not just
    this repo — a project CLAUDE.md only reaches sessions whose working
    directory is inside it.

    Ownership is limited to a delimited block:

        <!-- TINA:BEGIN ... -->  ...managed...  <!-- TINA:END -->

    Everything outside those markers is preserved byte-for-byte. If the file
    does not exist it is created containing only the block. Running this
    repeatedly is idempotent — the block is replaced in place, never
    appended. (The markers are the same ones the PowerShell module writes,
    so the two ports manage one block, not two.)

    The block is REGENERATED from current module state (module path plus the
    graduated functions in skills-source/), so it accumulates exactly as
    TINA accumulates. It is deliberately terse: this file loads into every
    session on the machine, so every line is a standing context cost.

    Args:
        path: Target CLAUDE.md. Defaults to ~/.claude/CLAUDE.md. Override in
            tests — never point tests at the real file.
        preview: Return the block that WOULD be written, touching nothing.

    Example:
        >>> print(tina.update_user_guidance(preview=True).block)
        >>> tina.update_user_guidance()   # writes ~/.claude/CLAUDE.md
    """
    target = Path(path) if path else Path.home() / '.claude' / 'CLAUDE.md'
    module_path = MODULE_ROOT / 'tina.py'
    cli_path = _REPO_ROOT / 'bin' / 'tina'
    guide = _REPO_ROOT / 'USER-GUIDE.md'

    graduated = sorted(get_provenance(), key=lambda p: str(p.get('function', '')))
    if graduated:
        grad_lines = '\n'.join(f"  - `{p.get('function')}` — from the `{p.get('skill')}` skill."
                               for p in graduated)
    else:
        grad_lines = '  - (none yet — bake one via the relay: see RELAY.md)'

    block = f"""{GUIDANCE_BEGIN}
## TINA — orchestration toolbox (v{VERSION})

TINA wraps external CLI tools with capture, timeout, retry, and structured
logging. Prefer it over hand-rolling process handling, timing, or exit-code
capture.

- **Python (3.10+, stdlib only):** `{module_path}` —
  `sys.path.insert(0, '{MODULE_ROOT}'); import tina`
- **Bash:** `{cli_path} run -- git status` (passes output and exit code
  through, logs the call); `tina --help` lists the pipeline/parallel/log commands.
- **Core functions:** `invoke_process` (one CLI call, retry/timeout),
  `invoke_pipeline` (ordered steps, fail-soft, end-of-run report),
  `start_job`/`wait_jobs` (parallel), `get_log` (what happened).
- **Graduated capabilities:**
{grad_lines}
- **Full guide:** `{guide}`
{GUIDANCE_END}"""

    if preview:
        return GuidanceResult(str(target), block, len(graduated), False, False, True)

    write_log('update_user_guidance', 'started',
              parameters={'path': str(target), 'graduated': len(graduated)})
    t0 = time.perf_counter()

    created = False
    existing = ''
    if target.exists():
        # newline='': keep CRLF/CR exactly as the user wrote them.
        with open(target, encoding='utf-8-sig', newline='') as fh:
            existing = fh.read()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        created = True

    pattern = re.compile(re.escape(GUIDANCE_BEGIN) + '.*?' + re.escape(GUIDANCE_END), re.DOTALL)
    had_block = bool(pattern.search(existing))
    if had_block:
        content = pattern.sub(lambda _m: block, existing)   # callable: no escape processing
    elif not existing.strip():
        content = block
    else:
        content = existing.rstrip() + '\n\n' + block
    if not content.endswith('\n'):
        content += '\n'
    tmp = target.with_name(target.name + '.tina-tmp')
    with open(tmp, 'w', encoding='utf-8', newline='') as fh:
        fh.write(content)
    os.replace(tmp, target)   # atomic: a crash never leaves a half-written CLAUDE.md

    write_log('update_user_guidance', 'succeeded', parameters={'path': str(target)},
              duration_ms=(time.perf_counter() - t0) * 1000.0,
              data={'created': created, 'replaced_block': had_block,
                    'graduated': len(graduated)})
    return GuidanceResult(str(target), block, len(graduated), created, had_block, False)


# ============================================================================
# CLI — the bash-facing front door (bin/tina wraps this)
# ============================================================================

def _to_jsonable(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return _to_jsonable(asdict(obj))
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(v) for v in obj]
    if isinstance(obj, datetime):
        return _iso(obj)
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


def _print_json(obj: Any) -> None:
    print(json.dumps(_to_jsonable(obj), indent=2, ensure_ascii=False))


def _cmd_from_spec(spec: dict) -> tuple[str, list[str]]:
    """'cmd' is an argv list, or a string run by /bin/sh -c."""
    cmd = spec.get('cmd')
    if isinstance(cmd, str):
        return ('sh', ['-c', cmd])
    if isinstance(cmd, list) and cmd:
        return (str(cmd[0]), [str(a) for a in cmd[1:]])
    raise ValueError(f"step/job '{spec.get('name')}' needs 'cmd' (argv list or shell string)")


def _load_spec(path: str, key: str) -> list[dict]:
    text = sys.stdin.read() if path == '-' else Path(path).read_text(encoding='utf-8')
    spec = json.loads(text)
    if isinstance(spec, dict):
        if key not in spec:
            raise ValueError(f'spec object needs a "{key}" list (got keys: {sorted(spec)})')
        spec = spec[key]
    if not isinstance(spec, list) or not spec:
        raise ValueError('spec must be a non-empty JSON list of objects')
    if not all(isinstance(x, dict) for x in spec):
        raise ValueError('every spec entry must be a JSON object')
    return spec


def _cli_job(file_path: str, args: list[str], timeout: float, ok_codes: list[int]) -> dict:
    """Private. A `tina parallel` job: one process call; a failed call raises."""
    r = invoke_process(file_path, args, timeout_seconds=timeout,
                       success_exit_codes=_as_list(ok_codes))
    if not r.succeeded:
        why = 'timed out' if r.timed_out else f'exit code {r.exit_code}'
        tail = r.stderr.strip().splitlines()[-1:] if r.stderr.strip() else []
        raise TINAError(why + (f': {tail[0]}' if tail else ''))
    return {'exit_code': r.exit_code, 'stdout': r.stdout, 'stderr': r.stderr}


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='tina', description='TINA — There Is No App. Bash front door to tina.py.')
    sub = p.add_subparsers(dest='command', required=True)

    sub.add_parser('info', help='version, paths, exported functions (JSON)')

    r = sub.add_parser('run', help='run one CLI tool with capture/timeout/retry/logging',
                       description='Runs CMD via invoke_process. By default replays the '
                       "child's captured stdout/stderr (as UTF-8 text, after it exits) and "
                       'exits 0 if its exit code is in --ok-codes, else with that code (124 on '
                       'timeout, 127 if the executable is missing, 128+N if killed by signal '
                       'N). --json prints the result object instead.')
    r.add_argument('--timeout', type=float, default=300)
    r.add_argument('--retry', type=int, default=0)
    r.add_argument('--retry-delay', type=float, default=2)
    r.add_argument('--ok-codes', default='0', help='comma-separated success exit codes')
    r.add_argument('--cwd')
    r.add_argument('--json', action='store_true')
    r.add_argument('cmd', nargs=argparse.REMAINDER, help='-- EXECUTABLE [ARGS...]')

    pl = sub.add_parser('pipeline', help='run ordered steps from a JSON spec, fail-soft',
                        description='SPEC is a JSON list (or {"steps": [...]}) of objects: '
                        'name, cmd (argv list or shell string), and optional critical, skip, '
                        'retry_count, retry_delay_seconds, timeout_seconds, '
                        'success_exit_codes. "-" reads stdin. Exit 0 if no step failed.')
    pl.add_argument('spec')
    pl.add_argument('--name', default='pipeline')
    pl.add_argument('--json', action='store_true')

    pa = sub.add_parser('parallel', help='run commands concurrently from a JSON spec',
                        description='SPEC is a JSON list (or {"jobs": [...]}) of objects: '
                        'name, cmd, optional timeout_seconds, success_exit_codes. '
                        'Exit 0 if every job succeeded.')
    pa.add_argument('spec')
    pa.add_argument('--timeout', type=float, default=600, help='total deadline, seconds')
    pa.add_argument('--json', action='store_true')

    lg = sub.add_parser('log', help='print log events as JSON lines')
    lg.add_argument('--date', help='UTC date YYYY-MM-DD (default today)')
    lg.add_argument('--function')
    lg.add_argument('--status', choices=STATUSES)
    lg.add_argument('--last', type=int)

    sc = sub.add_parser('scaffold', help='relay 1->2: scaffold a script into relay/staging/')
    sc.add_argument('skill_name')
    sc.add_argument('script_path')
    sc.add_argument('description')
    sc.add_argument('--relay-root')

    rg = sub.add_parser('register', help='relay 2->3: record provenance (needs eval evidence)')
    rg.add_argument('function_name')
    rg.add_argument('skill_path')
    rg.add_argument('eval_evidence_path')
    rg.add_argument('--notes', default='')

    sub.add_parser('provenance', help='list baked-function provenance records (JSON)')

    g = sub.add_parser('guidance', help="refresh TINA's block in ~/.claude/CLAUDE.md")
    g.add_argument('--path', help='target file (default ~/.claude/CLAUDE.md)')
    g.add_argument('--preview', action='store_true', help='print the block, write nothing')
    return p


def _exit_code(code: int | None) -> int:
    # A child killed by signal N reports -N; shells report 128+N.
    if code is None:
        return 1
    return 128 - code if code < 0 else code


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Exit codes: a run's own code (124 timeout, 127 not
    found, 128+N killed by signal N); pipeline/parallel 0 ok / 1 something
    failed; 2 for usage errors, bad specs and invalid arguments."""
    args = _build_parser().parse_args(argv)
    if os.name == 'posix' and threading.current_thread() is threading.main_thread():
        # SIGTERM -> SystemExit, so in-flight children are killed, not orphaned.
        signal.signal(signal.SIGTERM, _raise_exit)
    try:
        return _main(args)
    except (ValueError, OSError, json.JSONDecodeError, TINAError) as exc:
        print(f'tina {args.command}: {exc}', file=sys.stderr)
        return 2


def _main(args: argparse.Namespace) -> int:
    c = args.command

    if c == 'info':
        _print_json(get_info())
        return 0

    if c == 'run':
        cmd = list(args.cmd)
        if cmd and cmd[0] == '--':
            cmd = cmd[1:]
        if not cmd:
            print('tina run: missing command (tina run -- EXECUTABLE [ARGS...])', file=sys.stderr)
            return 2
        try:
            r = invoke_process(cmd[0], cmd[1:], working_directory=args.cwd,
                               timeout_seconds=args.timeout, retry_count=args.retry,
                               retry_delay_seconds=args.retry_delay,
                               success_exit_codes=[int(x) for x in args.ok_codes.split(',') if x])
        except TINAError as exc:   # executable not found (fail-fast)
            print(str(exc), file=sys.stderr)
            return 127
        if args.json:
            _print_json(r)
        else:
            sys.stdout.write(r.stdout)
            sys.stderr.write(r.stderr)
        if r.timed_out:
            return 124
        return 0 if r.succeeded else _exit_code(r.exit_code)

    if c == 'pipeline':
        steps = []
        for spec in _load_spec(args.spec, 'steps'):
            step = {k: v for k, v in spec.items() if k != 'cmd'}
            if 'cmd' in spec:
                step['file_path'], step['argument_list'] = _cmd_from_spec(spec)
            steps.append(step)
        report = invoke_pipeline(steps, name=args.name)
        if args.json:
            _print_json(report)
        else:
            print(format_pipeline_report(report))
        return 0 if report.succeeded else 1

    if c == 'parallel':
        specs = _load_spec(args.spec, 'jobs')
        names = [s.get('name') for s in specs]
        if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
            raise ValueError('every job needs a unique, non-empty "name"')
        planned = [(s['name'], *_cmd_from_spec(s),
                    # never outlive the overall deadline
                    min(float(s.get('timeout_seconds', args.timeout)), args.timeout),
                    s.get('success_exit_codes', [0])) for s in specs]
        started = []
        try:
            for name, fp, a, tmo, ok in planned:
                started.append(start_job(name, _cli_job, args=(fp, a, max(1.0, tmo), ok)))
        finally:
            report = wait_jobs(started, timeout_seconds=args.timeout)
        if args.json:
            _print_json(report)
        else:
            mark = {'succeeded': '✔', 'failed': '✖', 'timeout': '⏱'}
            print(f"Parallel {'SUCCEEDED' if report.succeeded else 'FAILED'} in "
                  f'{round(report.duration_ms)}ms: {report.succeeded_count} succeeded, '
                  f'{report.failed_count} failed, {report.timeout_count} timed out')
            for j in report.jobs:
                line = f'  {mark[j.status]} {j.name} [{j.status}] {round(j.duration_ms)}ms'
                print(line + (f' — {j.error}' if j.error else ''))
        return 0 if report.succeeded else 1

    if c == 'log':
        for e in get_log(date=args.date, function=args.function, status=args.status,
                         last=args.last):
            print(json.dumps(e, ensure_ascii=False))
        return 0

    if c == 'scaffold':
        _print_json(new_skill_scaffold(args.skill_name, args.script_path, args.description,
                                       relay_root=args.relay_root))
        return 0

    if c == 'register':
        _print_json(register_baked_function(args.function_name, args.skill_path,
                                            args.eval_evidence_path, notes=args.notes))
        return 0

    if c == 'provenance':
        _print_json(get_provenance())
        return 0

    if c == 'guidance':
        r = update_user_guidance(path=args.path, preview=args.preview)
        if args.preview:
            print(r.block)
        else:
            _print_json({k: v for k, v in asdict(r).items() if k != 'block'})
        return 0

    return 2  # pragma: no cover


if __name__ == '__main__':
    sys.exit(main())
