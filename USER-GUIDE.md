# TINA User Guide

**TINA — There Is No App.** A PowerShell module that accumulates capability as a byproduct of solving real problems, rather than being designed up front.

> **No PowerShell?** TINA also ships as a stdlib-only Python port, `TINA/tina.py`, with a bash front door, `bin/tina`. It behaves the same way and writes the same logs. **[PYTHON.md](PYTHON.md)** maps every function and example in this guide to Python and bash. The *why* in this guide applies to both ports unchanged.

This guide teaches you to use it, and to grow it. Install it, orchestrate something, read the logs, and eventually graduate your own capability into the module — this scaffold ships with none yet, on purpose.

---

## 1. The one idea

Most tools are designed, built, then used. TINA inverts that. You solve a real problem with a throwaway script; if the problem recurs, the script becomes a skill; if the skill *proves itself under formal evaluation*, its logic gets baked into the module as a permanent function. Capability accrues from work you were doing anyway.

The name echoes TINS ("There Is No Source", where a README regenerates code on demand) but inverts it: **there is no bespoke app to build at all** — only CLI tools, composed and orchestrated, that eventually crystallize into reusable functions. No UI, no service, no app shell. A growing toolbox.

Everything passes through three stages, in order, and nothing skips one:

```
 STAGE 1: AD HOC SCRIPT       STAGE 2: SKILL                STAGE 3: MODULE FUNCTION
 ────────────────────         ──────────────                ────────────────────────
 Written live, in-session,    Formalized by skill-creator   Logic baked into TINA.psm1
 to solve the task at hand.   into SKILL.md + scripts,      as a named, documented,
                              with eval/test cases.         logged public function.
 Throwaway by default.        Proven enough to exist.       Proven enough to keep.
```

The gate between Stage 2 and Stage 3 is deliberately strict: a skill graduates **only** after passing skill-creator's formal eval loop. "I've used it a lot and it works" does not qualify. That rule isn't just documentation — `Register-TINABakedFunction` refuses to record a graduation without evidence on disk.

**Who drives this?** Claude Code, primarily. TINA is designed so that an agent imports the module and calls its functions as the default path for orchestration work — not as a fallback. You'll see that reflected throughout: structured output over pretty printing, comment-based help on every function so a session can recall what something does without re-deriving it, and structured logs that survive the session that produced them.

That design goal is **not automatic**, and it was measured rather than assumed. In a repo with no agent-facing setup, fresh sessions given a task TINA was built for used it **0 times out of 2** — instead hand-rolling `Stopwatch` timing and `$LASTEXITCODE` capture across ~18 shell calls, standing in the directory that contained the one-call version. After adding the `CLAUDE.md` described in §2.1, the same task went to **3 out of 3 sessions using TINA**, with zero hand-rolled timing and 3–5 shell calls. Discovery is a thing you build, not a property the module has on its own.

---

## 2. Prerequisites and setup

**PowerShell 7+ (`pwsh`).** Not Windows PowerShell 5.1 — the module declares `#Requires -Version 7.0` and uses no compatibility shims. Check with `pwsh -v`.

If you don't have it on Windows:

```powershell
winget install --id Microsoft.PowerShell
```

> **Note:** the winget package installs as an MSIX, so `pwsh.exe` lives at the app-execution alias `%LOCALAPPDATA%\Microsoft\WindowsApps\pwsh.exe`. Shells opened *before* the install won't have `pwsh` on PATH — open a fresh one, or call the full path.

**Pester 5+** (only needed to run the test suite):

```powershell
Install-Module Pester -MinimumVersion 5.0 -Scope CurrentUser -Force
```

**Import the module.** All paths inside TINA derive from the module file's own location, so it works from any working directory:

```powershell
Import-Module ./TINA/TINA.psm1 -Force
```

> **⚠️ If you are an agent, that line will fail.** Claude Code's PowerShell tool runs **Windows PowerShell 5.1**, and TINA declares `#Requires -Version 7.0`, so a direct import is rejected: *"cannot be run because it contained a `#requires` statement for Windows PowerShell 7.0."* This is a **version** error, not a path error — retrying `./TINA/TINA.psm1` against `"$PWD/TINA/TINA.psm1"` will not help. Go through `pwsh` instead; see §2.1.

**Confirm it's alive.** `Get-TINAInfo` is the orientation call — the first thing a fresh session should run:

```powershell
Get-TINAInfo | Format-List

# Version           : 0.1.0
# ModuleRoot        : C:\...\TINA-public\TINA
# LogRoot           : C:\...\TINA-public\TINA\logs
# ExportedFunctions : {Format-TINAPipelineReport, Get-TINAInfo, Get-TINALog, ...}
```

Importing has no side effects beyond ensuring `logs/` and `skills-source/` exist. It writes no log events.

### 2.1 Making TINA reachable to an agent

Three things have to be true before a Claude Code session will actually use TINA. All three were established empirically — each one was, at some point, the thing silently blocking adoption.

**1. The invocation path must go through `pwsh`.** Because the PowerShell tool is 5.1, every TINA call from an agent is a subprocess hop. Two verified patterns:

```powershell
# Preferred — write a script, then run it. No nested-quoting problems,
# and the only form that stays readable for multi-step work.
& pwsh -NoProfile -ExecutionPolicy Bypass -File "<scratchpad>\task.ps1"

# One-liners only. Quoting gets painful fast beyond a single call.
& pwsh -NoProfile -Command "Import-Module '<abs-path>\TINA\TINA.psm1' -Force; (Invoke-TINAProcess git @('--version')).StdOut"
```

From the **Bash** tool the same applies, but paths must be Windows-style (`C:/Users/...`) — `pwsh` is a native Windows binary and will not resolve MSYS `/c/Users/...` paths. Use **absolute** module paths; relative ones only work when the child `pwsh` happens to inherit the right working directory.

**2. Something must tell the session TINA exists.** [`CLAUDE.md`](CLAUDE.md) at the repo root is auto-loaded into every session working here, which is why it's the primary mechanism: it's *injected*, not *matched*, so it has a 100% hit rate by construction. A skill would be *matched* against a trigger, and trigger rates are empirical properties you have to tune.

A project `CLAUDE.md` has a scope limit, though — it only reaches sessions whose working directory is inside this repo, which is where you *develop* TINA. To reach sessions in other projects, where you'd actually *use* it, run:

```powershell
Update-TINAUserGuidance          # writes ~/.claude/CLAUDE.md, loaded by every session on the machine
Update-TINAUserGuidance -WhatIfPreview   # see the block first, write nothing
```

It owns only a delimited block:

```
<!-- TINA:BEGIN — managed by Update-TINAUserGuidance; edits inside are overwritten -->
...
<!-- TINA:END -->
```

Everything outside those markers is preserved byte-for-byte, so it is safe to run against a `CLAUDE.md` you already maintain. Re-running **replaces** the block rather than appending, so the file cannot grow without bound — a real concern for a file that costs context in every session on the machine.

The block is regenerated from live module state (module path plus the graduated functions in `skills-source/`), which is how it "accumulates": bake a new capability through the relay, re-run this, and every session on the machine learns about it. Accumulation by regeneration-from-truth rather than by appending — appended notes rot, regenerated ones can't. Run it now, on this clean scaffold, and it will correctly report "none yet" — that's expected, not broken.

**3. Permissions must not silently block it.** Headless `claude -p` sessions cannot answer approval prompts, so anything not pre-allowlisted is auto-denied. If you benchmark agent behaviour this way, allowlist the commands the task needs in `.claude/settings.local.json`:

```json
{ "permissions": { "allow": ["PowerShell(pwsh *)", "PowerShell(Import-Module *)", "Bash(pwsh *)"] } }
```

Otherwise you will measure the permission system and mistake it for a finding about TINA.

---

## 3. Running a CLI tool — `Invoke-TINAProcess`

This is the workhorse. Every external program TINA touches goes through it, which is what makes the whole system observable: one choke point, one logging contract.

```powershell
$r = Invoke-TINAProcess git @('--version')

$r.Succeeded    # True
$r.ExitCode     # 0
$r.StdOut       # "git version 2.54.0.windows.1"
$r.Attempts     # 1
$r.DurationMs   # 78.4
```

Arguments go in as an **array**, never a concatenated string — they're passed through .NET's `ArgumentList`, so per-OS escaping is handled and a value containing spaces stays one argument:

```powershell
Invoke-TINAProcess gh @('pr', 'list', '--search', 'is:open draft:false', '--json', 'number')
```

### It fails soft

A non-zero exit code is not an exception — it's a result. You get an object back with `Succeeded = $false`, complete stdout and stderr, and your orchestration continues:

```powershell
$r = Invoke-TINAProcess docker @('pull', 'nonexistent:tag')
if (-not $r.Succeeded) {
    Write-Host "Pull failed (exit $($r.ExitCode)): $($r.StdErr)"
}
```

Pass `-ThrowOnFailure` when a caller genuinely wants an exception instead.

**The one deliberate exception:** if the executable can't be found on PATH, the function throws immediately. There's nothing to retry and every downstream step would be meaningless — this is a documented departure from fail-soft, not an oversight.

### Retries, timeouts, and odd exit codes

```powershell
# Retry a flaky network operation: 3 extra attempts, 5s → 10s → 20s backoff
Invoke-TINAProcess docker @('pull', 'alpine') -RetryCount 3 -RetryDelaySeconds 5

# Kill anything that hangs past 30 seconds (the whole process tree)
Invoke-TINAProcess slow-tool @('--crunch') -TimeoutSeconds 30

# grep-style tools where exit 1 means "found nothing", not "broke"
Invoke-TINAProcess rg @('needle', '.') -SuccessExitCodes 0, 1
```

Timeouts count as failures and are retryable. Each retry logs a `retried` event with the attempt number and reason, so the log tells you the story afterward.

---

## 4. Sequencing work — `Invoke-TINAPipeline`

When you have several steps that should run in order but *shouldn't* all die because step two failed, use a pipeline. This is TINA's error philosophy made executable: retry, skip, continue, and report at the end.

Steps are hashtables. Each needs a unique `Name` and exactly one of `Run` (a scriptblock) or `FilePath` (an external CLI, delegated to `Invoke-TINAProcess`):

```powershell
$report = Invoke-TINAPipeline -Name 'release-prep' -Step @(
    @{ Name = 'tests'
       FilePath = 'pwsh'
       ArgumentList = '-NoProfile', '-Command', 'Invoke-Pester -Path tests/'
       Critical = $true }                                   # nothing else matters if this fails

    @{ Name = 'fetch-tags'
       FilePath = 'git'; ArgumentList = 'fetch', '--tags'
       RetryCount = 2; RetryDelaySeconds = 3 }              # network — worth retrying

    @{ Name = 'changelog'
       Run = { git log --oneline -20 | Out-String } }       # inline PowerShell

    @{ Name = 'publish'
       Run = { ./publish.ps1 }
       Skip = $true }                                        # not today
)

$report | Format-TINAPipelineReport
```

```
Pipeline 'release-prep' SUCCEEDED in 4820ms
  3 succeeded, 0 failed, 1 skipped, 0 not run, 1 retries
  ✔ tests [succeeded] 3910ms, 1 attempt(s)
  ✔ fetch-tags [succeeded] 780ms, 2 attempt(s)
  ✔ changelog [succeeded] 130ms, 1 attempt(s)
  ⊘ publish [skipped] 0ms, 0 attempt(s)
```

`Format-TINAPipelineReport` is presentation only. The **report object** is the machine-facing truth, and it carries each step's status, attempt count, duration, error, and output:

```powershell
$report.Succeeded                                    # False if any step failed
$report.Steps | Where-Object Status -eq 'failed'
$report.Steps[2].Output                              # the changelog text
$report.RetriedCount
```

Step statuses are `succeeded`, `failed`, `skipped`, or `not_run`. The last one only appears after a `Critical` step fails — the pipeline stops and marks everything downstream as never attempted, so the report never implies work happened that didn't.

Malformed pipeline definitions (missing name, duplicate names, both `Run` and `FilePath`) throw during validation, **before any step executes**. A broken definition is a programming error, and softening it would just hide the bug.

---

## 5. Doing several things at once — `Start-TINAJob` / `Wait-TINAJob`

For fan-out work where sequential execution wastes wall-clock time:

```powershell
$repos = 'C:\src\web', 'C:\src\api', 'C:\src\infra'

foreach ($r in $repos) {
    Start-TINAJob -Name "fetch-$(Split-Path $r -Leaf)" -ArgumentList $r -ScriptBlock {
        param($path)
        git -C $path fetch --all | Out-String
    } | Out-Null
}

$report = Wait-TINAJob -All -TimeoutSeconds 300
$report.Jobs | Format-Table Name, Status, DurationMs
```

Jobs are named `TINA:<Name>` internally, which is how `-All` finds yours and leaves any unrelated background jobs alone. Collection is fail-soft — one job throwing never blocks the others, and jobs still running when the timeout expires are stopped and reported as `timeout` rather than silently abandoned.

> **Important:** a job runs in a fresh runspace and does **not** inherit TINA's module state. If the job body needs TINA functions, import the module inside the scriptblock.

Two jobs may not share a name while both are running — results would be unattributable, so `Start-TINAJob` throws. Collected jobs are removed from the job table unless you pass `-Keep`.

---

## 6. Reading what happened — the logs

Every function that does work logs structurally, whether or not anyone is watching. Logs are JSONL — one JSON object per line — in `TINA/logs/<yyyy-MM-dd>.jsonl`, one file per UTC day.

```json
{"timestamp":"2026-08-04T14:14:31.4135615Z","function":"Invoke-TINAProcess","status":"succeeded","parameters":{"FilePath":"git","ArgumentList":"rev-parse HEAD","TimeoutSeconds":"30","RetryCount":"0"},"duration_ms":78.4,"data":{"exit_code":0,"attempts":1,"timed_out":false}}
```

Read them back as objects rather than parsing text:

```powershell
Get-TINALog                                              # everything from today
Get-TINALog -Status failed                               # just the failures
Get-TINALog -Function Invoke-TINAProcess -Last 10        # recent CLI calls
Get-TINALog -Date (Get-Date).AddDays(-1) -Status retried # yesterday's retries

# What's been slow?
Get-TINALog | Sort-Object duration_ms -Descending | Select-Object -First 5 function, duration_ms
```

Statuses are `started`, `succeeded`, `failed`, `retried`, and `skipped`. A completed operation typically leaves a `started` event and one terminal event carrying `duration_ms`, plus a `retried` event per retry.

**Two safety properties worth knowing.** Writes are serialized through a cross-process named mutex, so parallel jobs can log concurrently without interleaving corrupt lines. And any parameter whose *name* looks secret-shaped — matching `token`, `secret`, `password`, `api_key`, `credential`, `bearer`, `auth` — is written as `[REDACTED]` before it touches disk. That's defense in depth, not a secrets feature: TINA has no credential handling and shouldn't be given any (see §8).

Logging never throws. If the mutex can't be acquired or the disk write fails, the event is dropped with a warning — observability must not be able to break the orchestration it observes.

Log files are gitignored. They're runtime state, not source.

---

## 7. The relay — graduating your own capability

This is the part that makes TINA accumulate rather than merely exist. The full operating procedure lives in [`relay/RELAY.md`](relay/RELAY.md); here's the shape of it.

### Stage 1 → 2: script becomes skill

**Trigger:** an ad hoc script has solved its task at least once in a live session, and the task looks like it'll recur. One-offs stay disposable — premature formalization is its own waste.

Walk [`relay/checklists/lifecycle-stage1-to-2.md`](relay/checklists/lifecycle-stage1-to-2.md). It asks whether the script is parameterized, whether logic lives in functions rather than a top-level body, whether it emits structured output, whether it's in-domain (orchestrating other CLI tools), and whether it touches secrets. Any unchecked box stops the process.

Then scaffold it:

```powershell
New-TINASkillScaffold -SkillName 'gh-pr-sweep' `
                      -ScriptPath ./sweep.ps1 `
                      -Description 'Sweeps stale PRs via gh.'
```

That creates `relay/staging/gh-pr-sweep/` with a filled-in `SKILL.md` and a copy of your script under `scripts/`. Hand that folder to skill-creator to formalize — refine the trigger phrases, add references, author eval cases. Install it. It's now Stage 2: proven enough to exist, not yet proven enough to bake.

### Stage 2 → 3: skill becomes module function

**Trigger:** the skill has passed skill-creator's formal eval loop. This is the hard gate.

Run the eval. On Windows, use the adapted harness in [`relay/tooling/eval-win/`](relay/tooling/eval-win/) — the upstream `run_eval.py` polls the `claude -p` stream with `select()`, which only works on sockets under Windows, and it assumes the skill under test isn't installed (both adaptations are documented in the harness docstring):

```powershell
python relay/tooling/eval-win/run_eval_win.py `
    --eval-set relay/candidates/<skill>/eval-set.json `
    --skill-path ~/.claude/skills/<skill> `
    --runs-per-query 3 --num-workers 8 --timeout 60 --verbose `
    > relay/candidates/<skill>/eval-evidence/run_eval-<date>.json
```

**Keep the output.** It is the gate artifact.

Then walk [`relay/checklists/lifecycle-stage2-to-3.md`](relay/checklists/lifecycle-stage2-to-3.md), bake the logic into `TINA.psm1` following the conventions in §9, add Pester tests, and register the graduation:

```powershell
Register-TINABakedFunction -FunctionName 'Invoke-TINAPrSweep' `
                           -SkillPath ./relay/staging/gh-pr-sweep `
                           -EvalEvidencePath ./relay/candidates/gh-pr-sweep/eval-evidence/run_eval-2026-08-04.json `
                           -Notes 'Sweeps stale PRs older than 30 days.'
```

This throws unless the function is actually exported, the skill folder actually contains a `SKILL.md`, and the evidence file actually exists. The proof bar is mechanical, not honor-system. On success it copies the skill into `TINA/skills-source/<FunctionName>/` and writes a `provenance.json` recording the source skill, the evidence path, the bake timestamp, and the repo commit — captured by dogfooding `Invoke-TINAProcess git rev-parse HEAD`.

### Auditing

```powershell
Get-TINAProvenance | Format-Table function, skill, baked_at, git_commit
```

A function with no provenance record is bootstrap infrastructure — the 14 functions this scaffold started with. Anything *else* without a record is a lifecycle violation worth investigating.

---

## 8. Things TINA deliberately does not do

**Secrets.** There is no SecretManagement integration and no environment-variable convention. This is a known gap, not an oversight — TINA runs single-user and local. If an orchestrated CLI needs auth, surface that requirement to the user and let the tool's own key chain handle it. Do not invent per-script credential handling, and do not add `-ApiKey`-style parameters to TINA functions.

**Sysadmin automation.** The center of gravity is *wrapping other CLI dev/AI tools into pipelines* — `gh`, `docker`, `git`, `claude`, package managers. The bar for "does this belong as a first-class TINA function" is: does it orchestrate, sequence, parallelize, retry, or monitor calls to external tools? Growing into adjacent domains organically is fine; drifting into general filesystem/registry/service manipulation is not.

**Multi-user or unattended operation.** Every current decision — log location, secrets stance, report format — assumes one local user. Revisit these assumptions deliberately before running TINA in CI or on shared infrastructure.

---

## 9. Adding a function (conventions)

If you're baking something in, match the house style. These are binding.

- **Runtime:** PowerShell 7+ (`pwsh`) only. `#Requires -Version 7.0` at the top of `TINA.psm1`. No 5.1 shims.
- **Naming:** approved Verb-Noun with the `TINA` prefix — `Invoke-TINAThing`. Check `Get-Verb` before inventing a verb. Private helpers use the `TINAInternal` noun and are not exported.
- **Help:** every public function gets `.SYNOPSIS`, `.DESCRIPTION`, a `.PARAMETER` per parameter, and at least one `.EXAMPLE`. This is what a session reads instead of re-deriving your logic — it is not optional decoration.
- **Logging:** log `started` and one terminal `succeeded`/`failed` with sanitized parameters and `duration_ms`; log `retried` per retry. Pure getters are exempt.
- **Fail-soft:** return a result object with `Succeeded = $false` rather than throwing. Fail-fast is allowed only where retrying is meaningless (e.g. an executable not found on PATH — nothing to retry), and must be documented in the help block as an explicit exception.
- **Structured output:** return `[pscustomobject]`. Never rely on `Write-Host` for anything that matters.
- **Secrets:** no credential handling anywhere. The log sanitizer redacts secret-shaped parameter values as defense in depth, not as a secrets feature — never add an `-ApiKey`-style parameter.
- **Tests:** add Pester coverage under `tests/`, and never let tests write to the real `TINA/logs/` — redirect with `Set-TINALogRoot -Path $TestDrive`.
- **Export:** add the name to the single `Export-ModuleMember` list at the bottom of `TINA.psm1`.

Run the suite:

```powershell
pwsh -NoProfile -Command "Invoke-Pester -Path tests/ -Output Detailed"
```

58 tests currently pass. A green suite is the completion gate for any change.

---

## 10. Function reference

Deep detail — every parameter, every result field — lives in the comment-based help. Run `Get-Help <function> -Full`.

| Function | Purpose |
|---|---|
| `Get-TINAInfo` | Module snapshot: version, paths, exported function inventory. The orientation call. |
| **Process** | |
| `Invoke-TINAProcess` | Run an external CLI with capture, timeout, retry/backoff, and logging. The choke point. |
| **Pipelines** | |
| `Invoke-TINAPipeline` | Run named steps in order, fail-soft, with an end-of-run report. |
| `Format-TINAPipelineReport` | Render a pipeline report as human-readable text. |
| **Parallel jobs** | |
| `Start-TINAJob` | Start named background work (thread job, falling back to process job). |
| `Wait-TINAJob` | Wait on jobs (or `-All`), collect fail-soft, report; stops anything past timeout. |
| **Logging** | |
| `Write-TINALog` | Append one structured JSONL event. Mutex-serialized; redacts secret-shaped keys. |
| `Get-TINALog` | Read events back as objects, filtered by date, function, status, or recency. |
| `Get-TINALogRoot` / `Set-TINALogRoot` | Inspect / redirect the log destination (tests point this at `$TestDrive`). |
| **Relay** | |
| `New-TINASkillScaffold` | Scaffold a Stage 1 script into a Stage 2 skill folder under `relay/staging/`. |
| `Register-TINABakedFunction` | Record a Stage 3 graduation. Refuses without eval evidence. |
| `Get-TINAProvenance` | List provenance records — what was baked, from which skill, on what evidence. |
| **Discovery** | |
| `Update-TINAUserGuidance` | Create/refresh TINA's managed block in `~/.claude/CLAUDE.md`, making it discoverable from any project. Idempotent; preserves your own content. |

---

## 11. Where to look next

| File | What it holds |
|---|---|
| [`CLAUDE.md`](CLAUDE.md) | Auto-loaded into every Claude Code session working in this repo: the `pwsh` invocation rules, which function replaces which raw command, and the proactive-graduation instruction. This is what makes TINA reachable to an agent. |
| [`relay/RELAY.md`](relay/RELAY.md) | The lifecycle graduation procedure, step by step. |
| [`relay/checklists/`](relay/checklists/) | The two gate checklists. Walk them; don't skip boxes. |
| `Get-Help <function> -Full` | Per-function detail, always current with the code. |

---

*TINA accumulates. The next script that solves a real problem twice is the next candidate.*
