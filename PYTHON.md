# TINA without PowerShell — the Python / bash port

`TINA/tina.py` is a single-file, **stdlib-only** port of `TINA/TINA.psm1` for
machines without `pwsh`. It needs Python 3.10+ and nothing else. Use it from
Python as a library, or from bash through `bin/tina`.

The behaviour matches the PowerShell module: the same fail-soft result
objects, retry and backoff, process-tree kill on timeout, and critical-step
abort. It writes the same JSONL log schema to the same `TINA/logs/` folder,
manages the same `~/.claude/CLAUDE.md` block, and follows the same relay
lifecycle. [USER-GUIDE.md](USER-GUIDE.md) is still the reference for *why*
things work the way they do. This page covers *how* to use them without
PowerShell.

## Name map

| PowerShell | Python | bash (`bin/tina …`) |
|---|---|---|
| `Get-TINAInfo` | `get_info()` | `info` |
| `Invoke-TINAProcess` | `invoke_process(file, args, …)` | `run [--timeout N --retry N --ok-codes 0,1 --cwd D --json] -- CMD…` |
| `Invoke-TINAPipeline` | `invoke_pipeline(steps, name=)` | `pipeline SPEC.json [--name N --json]` |
| `Format-TINAPipelineReport` | `format_pipeline_report(report)` | (default `pipeline` output) |
| `Start-TINAJob` / `Wait-TINAJob` | `start_job(name, fn, args=)` / `wait_jobs(jobs, all_jobs=, timeout_seconds=, keep=)` | `parallel SPEC.json [--timeout N --json]` |
| `Write-TINALog` / `Get-TINALog` | `write_log(...)` / `get_log(date=, function=, status=, last=)` | `log [--date --function --status --last]` |
| `Get/Set-TINALogRoot` | `get_log_root()` / `set_log_root(path)` | — |
| `New-TINASkillScaffold` | `new_skill_scaffold(name, script, description)` | `scaffold NAME SCRIPT DESCRIPTION` |
| `Register-TINABakedFunction` | `register_baked_function(fn, skill, evidence, notes=)` | `register FN SKILL EVIDENCE [--notes]` |
| `Get-TINAProvenance` | `get_provenance()` | `provenance` |
| `Update-TINAUserGuidance` | `update_user_guidance(path=, preview=)` | `guidance [--path P] [--preview]` |

Parameters are snake_case versions of the PowerShell ones (`-RetryCount` is
`retry_count`, and so on). Result objects are dataclasses with snake_case
fields (`r.succeeded`, `r.exit_code`, `r.stdout`). Fail-fast cases raise
`tina.TINAError`, and malformed arguments raise `ValueError`. Every function
has a full docstring: run `python3 -c "import sys; sys.path.insert(0,'TINA'); import tina; help(tina.invoke_process)"`.

## From Python

```python
import sys; sys.path.insert(0, '/abs/path/to/tina-public/TINA')
import tina

r = tina.invoke_process('git', ['--version'])
r.succeeded, r.exit_code, r.stdout, r.attempts, r.duration_ms

tina.invoke_process('docker', ['pull', 'alpine'], retry_count=3, retry_delay_seconds=5)
tina.invoke_process('rg', ['needle', '.'], success_exit_codes=[0, 1])

report = tina.invoke_pipeline(name='release-prep', steps=[
    {'name': 'tests', 'file_path': 'python3', 'argument_list': ['-m', 'unittest'], 'critical': True},
    {'name': 'fetch-tags', 'file_path': 'git', 'argument_list': ['fetch', '--tags'], 'retry_count': 2},
    {'name': 'changelog', 'run': lambda: tina.invoke_process('git', ['log', '--oneline', '-20']).stdout},
    {'name': 'publish', 'file_path': './publish.sh', 'skip': True},
])
print(tina.format_pipeline_report(report))

jobs = [tina.start_job(f'fetch-{p}', tina.invoke_process, args=('git', ['-C', p, 'fetch', '--all']))
        for p in ('/src/web', '/src/api')]
done = tina.wait_jobs(jobs, timeout_seconds=300)
[(j.name, j.status, j.output.succeeded if j.output else None) for j in done.jobs]

tina.get_log(status='failed')
```

## From bash

```bash
export PATH="/abs/path/to/tina-public/bin:$PATH"

tina run -- git status                 # replays the child's stdout/stderr, returns its exit code
tina run --timeout 30 --retry 2 -- gh pr list --json number
tina run --json -- docker pull alpine  # full result object as JSON
#   exit codes: 0 if the child's code is in --ok-codes, else the child's own;
#   124 on timeout; 127 if the executable is missing; 128+N if killed by
#   signal N; 2 for usage errors (bad spec, missing --cwd, invalid --timeout)

cat > steps.json <<'JSON'
[
  {"name": "tests", "cmd": ["python3", "-m", "unittest"], "critical": true},
  {"name": "fetch", "cmd": ["git", "fetch", "--tags"], "retry_count": 2},
  {"name": "notes", "cmd": "git log --oneline -5 | tee notes.txt"}
]
JSON
tina pipeline steps.json --name checks   # exit 0 when no step failed

echo '[{"name":"web","cmd":["git","-C","/src/web","fetch"]},
       {"name":"api","cmd":["git","-C","/src/api","fetch"]}]' | tina parallel - --timeout 300

tina log --status failed --last 10 | jq .
```

In a spec, `cmd` is either an argv list, which runs with no shell and no
re-quoting, or a string, which runs through `sh -c`. Optional keys for
pipeline steps are `critical`, `skip`, `retry_count`, `retry_delay_seconds`,
`timeout_seconds` and `success_exit_codes`. Parallel jobs take
`timeout_seconds` and `success_exit_codes`. Pass `-` as the spec to read it
from stdin.

`tina run` captures the child's output and replays it after the child exits.
The output is decoded as UTF-8, and undecodable bytes become U+FFFD. Nothing
streams while the command runs, and stdout and stderr arrive as two separate
blocks. For binary output or live progress, call the tool directly, or read
`--json`.

## Where the port differs, and why

- **Jobs are processes, not threads.** `Wait-TINAJob` *stops* jobs that
  outlive the deadline, and Python threads cannot be stopped. So
  `start_job` runs each job in its own process and process group, and
  timeouts really do kill it. `timeout_seconds` is one total deadline across
  all the jobs waited on, the same as the PowerShell module.
  - On Linux, jobs start with `fork`. Lambdas and closures work, and the job
    sees a copy of the parent's state, including the log root.
  - On macOS and Windows, `spawn` is used instead, following each platform's
    own default, so the callable and its arguments must be picklable
    (module-level functions).
  - The return value must always be picklable. `duration_ms` is measured
    inside the job.
- **How a job is stopped.** It gets SIGTERM to its process group, which the
  job turns into `SystemExit`. An `invoke_process` call running inside the
  job therefore kills its own child tree on the way out. That matters
  because `invoke_process` children run in a separate group, which a
  group-kill alone would not reach. Whatever is left 1 s later gets SIGKILL.
  A job that ignores `SystemExit` or blocks it can still leave such children
  behind. `tina parallel` additionally caps each job's own timeout at the
  overall deadline.
- **Jobs cannot start jobs.** They are daemonic processes.
- **The job table is TINA-only.** `wait_jobs(all_jobs=True)` collects
  exactly the jobs `start_job` created. Unlike PowerShell's `Get-Job`, no
  foreign jobs are ever visible to it.
- **Log lock.** The Windows named mutex becomes an exclusive `flock` on
  `TINA/logs/.tina-log.lock` (gitignored), plus an in-process lock, with the
  same 5 s give-up.
- **Log content.** The file layout and top-level keys are the same
  (`timestamp`, `function`, `status`, `parameters`, `duration_ms`, `error`,
  `data`), so `get_log` and `Get-TINALog` can read each other's files. The
  values differ in three ways:
  - `function` carries the Python name (`invoke_process`).
  - Keys inside `parameters` are snake_case (`file_path`, `retry_count`…).
  - Timestamps have 6 fractional digits rather than .NET's 7.

  Filter on the names the writing port uses.
- **The managed CLAUDE.md block.** It now tells sessions to use Python or
  bash rather than routing through `pwsh`. It keeps the same markers, so
  whichever port ran last owns the one block. Line endings outside the block
  are preserved, and the file is replaced atomically.
- **Secrets in arguments are masked in the log.** This is an improvement the
  PowerShell module does not have yet. Both ports redact parameters whose
  *names* look secret, but only the Python port also masks secret-shaped
  *values* inside the logged command line. It masks:
  - the value after `--token`/`--password`-style flags;
  - secret-named `key=value` pairs;
  - `Authorization:` header values and `Bearer`/`Basic`/`token` schemes;
  - `user:pass@` in URLs.

  The process itself still gets the real arguments. Over-masking (for
  example git's `--author`) is the accepted cost. Log files are created
  `0600`. This is defence in depth, not a secrets feature: still keep
  credentials out of arguments where the tool allows it.
- **Arguments.** A plain string for `argument_list` or `success_exit_codes`
  becomes a one-element list, the way PowerShell's `[string[]]` and
  `[int[]]` coerce a scalar.

## Conventions for baking a function into `tina.py`

These are §9 of the user guide, translated:

- Use a `verb_noun` snake_case name that keeps the PowerShell verb vocabulary
  (`invoke_`, `get_`, `new_`, `register_`…). Private helpers start with `_`.
- Write a docstring with a summary, a description, `Args:` for every
  parameter, and at least one `Example:`. The scaffold test enforces the
  docstring and the example.
- Follow the logging contract: `started`, then one terminal
  `succeeded`/`failed` with `duration_ms`, plus `retried` per retry. Pure
  getters are exempt.
- Return a fail-soft dataclass result. Any fail-fast case raises `TINAError`
  and must be documented in the docstring.
- Don't add `api_key`-style parameters.
- Add the name to `__all__`. That list is the export list, and
  `register_baked_function` checks it.
- Add `unittest` coverage under `tests/python/` that goes through
  `TinaTestCase`, which redirects logs into a temp dir. Keep the suite green:

```bash
python3 -m unittest discover -s tests/python -t tests/python
```
