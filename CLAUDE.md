# Claude Code Instructions — TINA

This file is intentionally short. The canonical document is `USER-GUIDE.md`
(how to use TINA) and `relay/RELAY.md` (the graduation procedure). Do not
duplicate their content here — duplicated detail drifts.

## TINA is the default path for orchestration work

This repo *is* TINA: a PowerShell 7 module that wraps external CLI tools with
capture, timeout, retry, and structured logging. Import it and call it rather
than re-deriving what it already does.

### ⚠️ You cannot import TINA from the PowerShell tool directly

**The PowerShell tool runs Windows PowerShell 5.1. TINA declares
`#Requires -Version 7.0`, so a direct `Import-Module` fails** with
*"cannot be run because it contained a #requires statement for Windows
PowerShell 7.0"*. This is not a path problem — do not waste turns retrying
`./TINA/TINA.psm1` vs `"$PWD/TINA/TINA.psm1"`. Always go through `pwsh`:

**Preferred — write a script, then run it** (no nested-quoting problems, and the
only pattern that stays readable for multi-step work):

```powershell
# 1. Write <scratchpad>/task.ps1 with your TINA code, starting with:
#      Import-Module '<absolute-path-to-repo>\TINA\TINA.psm1' -Force
# 2. Then run it:
& pwsh -NoProfile -ExecutionPolicy Bypass -File "<scratchpad>\task.ps1"
```

**One-liners only** — quoting gets painful fast beyond a single call:

```powershell
& pwsh -NoProfile -Command "Import-Module '<abs-path>\TINA\TINA.psm1' -Force; (Invoke-TINAProcess git @('--version')).StdOut"
```

From the **Bash** tool the same applies, but paths must be Windows-style
(`C:/Users/...`) — `pwsh` is a native Windows binary and will not resolve
MSYS `/c/Users/...` paths.

Use an **absolute** module path. `./TINA/TINA.psm1` only works when the child
`pwsh` inherits the repo as its working directory; absolute paths always work.

| When you are about to... | Use this instead |
|---|---|
| run an external CLI (`git`, `gh`, `docker`, `claude`) | `Invoke-TINAProcess` — capture, timeout, retry, logged |
| run several commands in sequence | `Invoke-TINAPipeline` — fail-soft, end-of-run report |
| run several commands concurrently | `Start-TINAJob` / `Wait-TINAJob` |
| hand-roll `Stopwatch` timing, `$LASTEXITCODE` capture, or `2>&1` merging | stop — that is already `Invoke-TINAProcess`'s result object |
| work out what happened in an earlier run | `Get-TINALog` |

`Get-TINAInfo` lists everything exported. `Get-Help <function> -Full` has the
per-parameter detail; don't guess at parameters.

## Rules

- **pwsh 7+ only.** The module declares `#Requires -Version 7.0`. No Windows
  PowerShell 5.1 compatibility shims.
- **Never add an `-ApiKey`-style parameter to a TINA function.** Arguments are
  logged. Surface the auth requirement to the user and let the orchestrated
  tool's own key chain handle it.
- **Adding a function?** Follow the conventions in `USER-GUIDE.md` §9:
  approved Verb-Noun with the `TINA` prefix, full comment-based help, the
  logging contract, fail-soft result object, Pester tests, and the export
  list.
- **Keep the suite green:** `Invoke-Pester -Path tests/`. Tests must never
  write to the real `TINA/logs/` — redirect with `Set-TINALogRoot -Path
  $TestDrive`.

## Proactive graduation

When an ad hoc script has solved a real task **more than once**, say so and
offer to run it through the relay — don't wait to be asked. Scaffold it with
`New-TINASkillScaffold`. A skill becomes a module function only after passing
skill-creator's formal eval loop; `Register-TINABakedFunction` enforces that
and will refuse without evidence on disk.
