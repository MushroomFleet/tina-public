#Requires -Version 7.0
Set-StrictMode -Version 3.0

# ============================================================================
# TINA — There Is No App
# Single-file PowerShell module. See USER-GUIDE.md for how to use it and
# relay/RELAY.md for how new functions get added to it.
# Functions accumulate here via the lifecycle: ad hoc script -> skill -> baked
# function. Do not add functions that skipped the lifecycle, except the
# bootstrap infrastructure this scaffold already contains.
# ============================================================================

#region Module state
$script:TINAVersion    = '0.1.0'
$script:TINAModuleRoot = $PSScriptRoot
$script:TINALogRoot    = Join-Path $PSScriptRoot 'logs'

foreach ($dir in $script:TINALogRoot, (Join-Path $PSScriptRoot 'skills-source')) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}
#endregion Module state

#region Introspection

function Get-TINAInfo {
    <#
    .SYNOPSIS
        Returns a structured snapshot of the TINA module.
    .DESCRIPTION
        The orientation call for a fresh session: version, module root, current
        log root, and the exported function inventory. Pure getter — writes no
        log events.
    .EXAMPLE
        Get-TINAInfo | Format-List
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param()

    $exports = (Get-Module | Where-Object Path -eq (Join-Path $script:TINAModuleRoot 'TINA.psm1')).ExportedFunctions.Keys
    [pscustomobject]@{
        Version           = $script:TINAVersion
        ModuleRoot        = $script:TINAModuleRoot
        LogRoot           = $script:TINALogRoot
        ExportedFunctions = @($exports | Sort-Object)
    }
}

#endregion Introspection

#region Logging

function Get-TINALogRoot {
    <#
    .SYNOPSIS
        Returns the directory TINA writes JSONL logs to.
    .EXAMPLE
        Get-TINALogRoot
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param()
    $script:TINALogRoot
}

function Set-TINALogRoot {
    <#
    .SYNOPSIS
        Redirects TINA logging to a different directory.
    .DESCRIPTION
        Creates the directory if needed. Used by tests to log into a temp
        drive, and available if logs ever need to live elsewhere.
    .PARAMETER Path
        Target directory for JSONL log files.
    .EXAMPLE
        Set-TINALogRoot -Path $TestDrive
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [string]$Path
    )
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
    $script:TINALogRoot = (Resolve-Path -LiteralPath $Path).Path
}

function ConvertTo-TINAInternalSanitized {
    # Private. Redacts secret-shaped keys, stringifies and truncates values.
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([hashtable]$Parameters)

    $secretPattern = '(?i)(token|secret|password|passwd|pwd|api[-_]?key|credential|bearer|auth)'
    $maxLen = 500
    $out = [ordered]@{}
    foreach ($key in $Parameters.Keys) {
        if ($key -match $secretPattern) {
            $out[$key] = '[REDACTED]'
            continue
        }
        $value = $Parameters[$key]
        $text = if ($null -eq $value) { '' }
                elseif ($value -is [string]) { $value }
                elseif ($value -is [System.Collections.IDictionary] -or $value -is [array]) {
                    $value | ConvertTo-Json -Compress -Depth 3
                }
                else { "$value" }
        if ($text.Length -gt $maxLen) {
            $text = $text.Substring(0, $maxLen) + '…[truncated]'
        }
        $out[$key] = $text
    }
    $out
}

function Write-TINALog {
    <#
    .SYNOPSIS
        Appends one structured JSONL event to today's TINA log file.
    .DESCRIPTION
        The logging backbone of TINA. Serialized across threads
        and processes via the named mutex 'TINA-log-mutex'. Secret-shaped
        parameter names are redacted before hitting disk.
        Never throws on write failure — logging must not break orchestration.
    .PARAMETER Function
        Name of the TINA function emitting the event.
    .PARAMETER Status
        started | succeeded | failed | retried | skipped.
    .PARAMETER Parameters
        Hashtable of invocation parameters; sanitized before writing.
    .PARAMETER DurationMs
        Elapsed milliseconds, for terminal events.
    .PARAMETER ErrorMessage
        Error text, for failed/retried events.
    .PARAMETER Data
        Extra structured fields (exit codes, counts, etc.).
    .EXAMPLE
        Write-TINALog -Function 'Invoke-TINAProcess' -Status started -Parameters @{ FilePath = 'gh' }
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [string]$Function,

        [Parameter(Mandatory)]
        [ValidateSet('started', 'succeeded', 'failed', 'retried', 'skipped')]
        [string]$Status,

        [hashtable]$Parameters,
        [Nullable[double]]$DurationMs,
        [string]$ErrorMessage,
        [hashtable]$Data
    )

    $event = [ordered]@{
        timestamp = [datetime]::UtcNow.ToString('o')
        function  = $Function
        status    = $Status
    }
    if ($Parameters)            { $event.parameters  = ConvertTo-TINAInternalSanitized -Parameters $Parameters }
    if ($null -ne $DurationMs)  { $event.duration_ms = [math]::Round($DurationMs, 2, [System.MidpointRounding]::AwayFromZero) }
    if ($ErrorMessage)          { $event.error       = $ErrorMessage }
    if ($Data)                  { $event.data        = $Data }

    if (-not (Test-Path -LiteralPath $script:TINALogRoot)) {
        New-Item -ItemType Directory -Path $script:TINALogRoot -Force | Out-Null
    }
    $file = Join-Path $script:TINALogRoot ([datetime]::UtcNow.ToString('yyyy-MM-dd') + '.jsonl')
    $line = $event | ConvertTo-Json -Depth 6 -Compress

    $mutex = [System.Threading.Mutex]::new($false, 'TINA-log-mutex')
    $acquired = $false
    try {
        $acquired = $mutex.WaitOne(5000)
        if (-not $acquired) {
            Write-Warning "Write-TINALog: could not acquire log mutex within 5s; event dropped: $line"
            return
        }
        Add-Content -LiteralPath $file -Value $line -Encoding utf8
    }
    catch {
        Write-Warning "Write-TINALog: write failed ($($_.Exception.Message)); event dropped."
    }
    finally {
        if ($acquired) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Get-TINALog {
    <#
    .SYNOPSIS
        Reads TINA JSONL log events back as objects.
    .DESCRIPTION
        Reads the log file for the given UTC date (default: today) and applies
        optional filters. Missing file yields an empty result. Malformed lines
        are skipped with a warning.
    .PARAMETER Date
        UTC date whose log file to read. Defaults to today.
    .PARAMETER Function
        Only events from this TINA function.
    .PARAMETER Status
        Only events with this status.
    .PARAMETER Last
        Return only the last N matching events.
    .EXAMPLE
        Get-TINALog -Function Invoke-TINAProcess -Status failed -Last 10
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject[]])]
    param(
        [datetime]$Date = [datetime]::UtcNow,
        [string]$Function,
        [ValidateSet('started', 'succeeded', 'failed', 'retried', 'skipped')]
        [string]$Status,
        [int]$Last
    )

    $file = Join-Path $script:TINALogRoot ($Date.ToString('yyyy-MM-dd') + '.jsonl')
    if (-not (Test-Path -LiteralPath $file)) { return @() }

    # -DateKind String (pwsh 7.5+) keeps timestamps as the strings the schema
    # promises; older pwsh would silently deserialize them as [datetime].
    $parseArgs = @{}
    if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) {
        $parseArgs.DateKind = 'String'
    }
    $events = foreach ($line in [System.IO.File]::ReadAllLines($file)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        try { $line | ConvertFrom-Json @parseArgs }
        catch { Write-Warning "Get-TINALog: skipping malformed line: $line" }
    }
    if ($Function) { $events = @($events | Where-Object function -eq $Function) }
    if ($Status)   { $events = @($events | Where-Object status -eq $Status) }
    if ($Last)     { $events = @($events | Select-Object -Last $Last) }
    @($events)
}

#endregion Logging

#region Process

function Invoke-TINAInternalProcessOnce {
    # Private. One attempt: start, capture, wait, kill on timeout.
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [string]$ResolvedPath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [int]$TimeoutSeconds,
        [int[]]$SuccessExitCodes
    )

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName               = $ResolvedPath
    $psi.WorkingDirectory       = $WorkingDirectory
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError  = $true
    $psi.UseShellExecute        = $false
    foreach ($a in $ArgumentList) { $psi.ArgumentList.Add($a) }

    $proc = [System.Diagnostics.Process]::Start($psi)
    $outTask = $proc.StandardOutput.ReadToEndAsync()
    $errTask = $proc.StandardError.ReadToEndAsync()

    $timedOut = -not $proc.WaitForExit($TimeoutSeconds * 1000)
    if ($timedOut) {
        try { $proc.Kill($true) } catch { }   # $true = entire process tree
        $proc.WaitForExit()
    }
    [System.Threading.Tasks.Task]::WaitAll(@($outTask, $errTask))

    $exitCode = if ($timedOut) { $null } else { $proc.ExitCode }
    [pscustomobject]@{
        ExitCode  = $exitCode
        StdOut    = $outTask.Result
        StdErr    = $errTask.Result
        TimedOut  = $timedOut
        Succeeded = (-not $timedOut) -and ($exitCode -in $SuccessExitCodes)
    }
}

function Invoke-TINAProcess {
    <#
    .SYNOPSIS
        Runs an external CLI tool with capture, timeout, retry/backoff, and
        structured logging.
    .DESCRIPTION
        TINA's single choke point for external processes.
        Fail-soft: returns a result object with Succeeded=$false rather than
        throwing, unless -ThrowOnFailure is set. Documented fail-fast
        exception: a missing executable throws immediately — nothing to retry.
    .PARAMETER FilePath
        Executable name (resolved on PATH) or absolute path.
    .PARAMETER ArgumentList
        Arguments as an array; passed without re-quoting.
    .PARAMETER WorkingDirectory
        Working directory for the process. Defaults to the current location.
    .PARAMETER TimeoutSeconds
        Wall-clock limit per attempt. Default 300.
    .PARAMETER RetryCount
        Extra attempts after a failure. Default 0.
    .PARAMETER RetryDelaySeconds
        Base backoff delay; doubles each retry. Default 2.
    .PARAMETER SuccessExitCodes
        Exit codes treated as success. Default @(0).
    .PARAMETER ThrowOnFailure
        Throw after the final failed attempt instead of returning fail-soft.
    .EXAMPLE
        Invoke-TINAProcess -FilePath gh -ArgumentList 'pr','list','--json','number'
    .EXAMPLE
        Invoke-TINAProcess -FilePath docker -ArgumentList 'pull','alpine' -RetryCount 3 -RetryDelaySeconds 5
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory, Position = 0)]
        [string]$FilePath,

        [Parameter(Position = 1)]
        [string[]]$ArgumentList = @(),

        [string]$WorkingDirectory = (Get-Location).Path,
        [ValidateRange(1, 86400)]
        [int]$TimeoutSeconds = 300,
        [ValidateRange(0, 10)]
        [int]$RetryCount = 0,
        [ValidateRange(0.1, 3600)]
        [double]$RetryDelaySeconds = 2,
        [int[]]$SuccessExitCodes = @(0),
        [switch]$ThrowOnFailure
    )

    $logParams = @{
        FilePath       = $FilePath
        ArgumentList   = ($ArgumentList -join ' ')
        TimeoutSeconds = $TimeoutSeconds
        RetryCount     = $RetryCount
    }

    $cmd = Get-Command -Name $FilePath -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $cmd) {
        Write-TINALog -Function 'Invoke-TINAProcess' -Status failed -Parameters $logParams `
            -ErrorMessage "Executable not found: $FilePath"
        throw "Invoke-TINAProcess: executable '$FilePath' not found on PATH. (Deliberate fail-fast — nothing to retry.)"
    }

    Write-TINALog -Function 'Invoke-TINAProcess' -Status started -Parameters $logParams
    $startedAt = [datetime]::UtcNow
    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    $attempts = 0
    $attempt = $null
    while ($true) {
        $attempts++
        $attempt = Invoke-TINAInternalProcessOnce -ResolvedPath $cmd.Source `
            -ArgumentList $ArgumentList -WorkingDirectory $WorkingDirectory `
            -TimeoutSeconds $TimeoutSeconds -SuccessExitCodes $SuccessExitCodes

        if ($attempt.Succeeded -or $attempts -gt $RetryCount) { break }

        $reason = if ($attempt.TimedOut) { "timed out after ${TimeoutSeconds}s" }
                  else { "exit code $($attempt.ExitCode)" }
        Write-TINALog -Function 'Invoke-TINAProcess' -Status retried -Parameters $logParams `
            -ErrorMessage $reason -Data @{ attempt = $attempts }
        Start-Sleep -Seconds ($RetryDelaySeconds * [math]::Pow(2, $attempts - 1))
    }

    $sw.Stop()
    $result = [pscustomobject]@{
        FilePath     = $FilePath
        ArgumentList = $ArgumentList
        ExitCode     = $attempt.ExitCode
        StdOut       = $attempt.StdOut
        StdErr       = $attempt.StdErr
        TimedOut     = $attempt.TimedOut
        Succeeded    = $attempt.Succeeded
        Attempts     = $attempts
        DurationMs   = $sw.Elapsed.TotalMilliseconds
        StartedAt    = $startedAt
        FinishedAt   = [datetime]::UtcNow
    }

    $terminal = if ($result.Succeeded) { 'succeeded' } else { 'failed' }
    Write-TINALog -Function 'Invoke-TINAProcess' -Status $terminal -Parameters $logParams `
        -DurationMs $result.DurationMs `
        -ErrorMessage $(if (-not $result.Succeeded) {
            if ($result.TimedOut) { 'timed out' } else { "exit code $($result.ExitCode)" } }) `
        -Data @{ exit_code = $result.ExitCode; attempts = $attempts; timed_out = $result.TimedOut }

    if (-not $result.Succeeded -and $ThrowOnFailure) {
        throw "Invoke-TINAProcess: '$FilePath' failed after $attempts attempt(s): $($result.StdErr)"
    }
    $result
}

#endregion Process

#region Pipeline

function Invoke-TINAPipeline {
    <#
    .SYNOPSIS
        Runs a sequence of named steps fail-soft and returns an end-of-run report.
    .DESCRIPTION
        TINA's error philosophy made executable: steps retry with backoff,
        failures don't halt the run (unless a step is marked Critical — the
        documented fail-fast exception), skipped work is recorded, and the
        returned report object states exactly what succeeded, failed,
        retried, and was skipped.
    .PARAMETER Step
        Ordered array of step hashtables. Each needs a unique Name and exactly
        one of: Run (scriptblock) or FilePath (external CLI, delegated to
        Invoke-TINAProcess). Optional per step: ArgumentList, TimeoutSeconds,
        SuccessExitCodes, RetryCount, RetryDelaySeconds, Critical, Skip.
    .PARAMETER Name
        Pipeline name used in logs and the report. Default 'pipeline'.
    .EXAMPLE
        $report = Invoke-TINAPipeline -Name release -Step @(
            @{ Name = 'tests';  FilePath = 'pwsh'; ArgumentList = '-NoProfile','-Command','Invoke-Pester'; Critical = $true }
            @{ Name = 'build';  Run = { dotnet build }; RetryCount = 1 }
            @{ Name = 'notify'; Run = { Write-Output 'done' } }
        )
        $report | Format-TINAPipelineReport
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)]
        [hashtable[]]$Step,

        [string]$Name = 'pipeline'
    )

    # --- Validation (fail-fast: malformed definitions are programming errors) ---
    if ($Step.Count -eq 0) { throw 'Invoke-TINAPipeline: -Step is empty; nothing to orchestrate.' }
    $names = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($s in $Step) {
        if (-not $s.ContainsKey('Name') -or [string]::IsNullOrWhiteSpace($s.Name)) {
            throw 'Invoke-TINAPipeline: every step needs a non-empty Name.'
        }
        if (-not $names.Add($s.Name)) {
            throw "Invoke-TINAPipeline: duplicate step name '$($s.Name)'."
        }
        $hasRun = $s.ContainsKey('Run') -and $s.Run -is [scriptblock]
        $hasFile = $s.ContainsKey('FilePath') -and -not [string]::IsNullOrWhiteSpace($s.FilePath)
        if ($hasRun -eq $hasFile) {
            throw "Invoke-TINAPipeline: step '$($s.Name)' must define exactly one of Run (scriptblock) or FilePath."
        }
    }

    Write-TINALog -Function 'Invoke-TINAPipeline' -Status started `
        -Parameters @{ Name = $Name; StepCount = $Step.Count }
    $startedAt = [datetime]::UtcNow
    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    $results = [System.Collections.Generic.List[pscustomobject]]::new()
    $totalRetries = 0
    $abort = $false

    foreach ($s in $Step) {
        if ($abort) {
            $results.Add([pscustomobject]@{
                Name = $s.Name; Status = 'not_run'; Attempts = 0
                DurationMs = 0.0; Error = $null; Output = $null
            })
            continue
        }
        if ($s.ContainsKey('Skip') -and $s.Skip) {
            Write-TINALog -Function 'Invoke-TINAPipeline' -Status skipped `
                -Parameters @{ Name = $Name; Step = $s.Name }
            $results.Add([pscustomobject]@{
                Name = $s.Name; Status = 'skipped'; Attempts = 0
                DurationMs = 0.0; Error = $null; Output = $null
            })
            continue
        }

        $retryCount = if ($s.ContainsKey('RetryCount')) { [int]$s.RetryCount } else { 0 }
        $retryDelay = if ($s.ContainsKey('RetryDelaySeconds')) { [double]$s.RetryDelaySeconds } else { 2.0 }
        $critical   = $s.ContainsKey('Critical') -and $s.Critical

        $stepSw = [System.Diagnostics.Stopwatch]::StartNew()
        $attempts = 0
        $stepError = $null
        $output = $null
        $succeeded = $false

        while ($true) {
            $attempts++
            $stepError = $null
            try {
                if ($s.ContainsKey('Run') -and $s.Run -is [scriptblock]) {
                    $output = & $s.Run
                    $succeeded = $true
                }
                else {
                    $procArgs = @{
                        FilePath     = $s.FilePath
                        ArgumentList = if ($s.ContainsKey('ArgumentList')) { [string[]]$s.ArgumentList } else { @() }
                    }
                    if ($s.ContainsKey('TimeoutSeconds'))   { $procArgs.TimeoutSeconds   = [int]$s.TimeoutSeconds }
                    if ($s.ContainsKey('SuccessExitCodes')) { $procArgs.SuccessExitCodes = [int[]]$s.SuccessExitCodes }
                    $output = Invoke-TINAProcess @procArgs
                    $succeeded = $output.Succeeded
                    if (-not $succeeded) {
                        $stepError = if ($output.TimedOut) { 'timed out' } else { "exit code $($output.ExitCode)" }
                    }
                }
            }
            catch {
                $succeeded = $false
                $stepError = $_.Exception.Message
            }

            if ($succeeded -or $attempts -gt $retryCount) { break }

            $totalRetries++
            Write-TINALog -Function 'Invoke-TINAPipeline' -Status retried `
                -Parameters @{ Name = $Name; Step = $s.Name } `
                -ErrorMessage $stepError -Data @{ attempt = $attempts }
            Start-Sleep -Seconds ($retryDelay * [math]::Pow(2, $attempts - 1))
        }
        $stepSw.Stop()

        $results.Add([pscustomobject]@{
            Name       = $s.Name
            Status     = if ($succeeded) { 'succeeded' } else { 'failed' }
            Attempts   = $attempts
            DurationMs = $stepSw.Elapsed.TotalMilliseconds
            Error      = if ($succeeded) { $null } else { $stepError }
            Output     = $output
        })

        if (-not $succeeded -and $critical) {
            $abort = $true   # documented fail-fast exception: remaining steps are meaningless
        }
    }

    $sw.Stop()
    $counts = @{
        succeeded = @($results | Where-Object Status -eq 'succeeded').Count
        failed    = @($results | Where-Object Status -eq 'failed').Count
        skipped   = @($results | Where-Object Status -eq 'skipped').Count
        not_run   = @($results | Where-Object Status -eq 'not_run').Count
    }
    $report = [pscustomobject]@{
        PipelineName   = $Name
        Succeeded      = ($counts.failed -eq 0)
        StartedAt      = $startedAt
        FinishedAt     = [datetime]::UtcNow
        DurationMs     = $sw.Elapsed.TotalMilliseconds
        Steps          = @($results)
        SucceededCount = $counts.succeeded
        FailedCount    = $counts.failed
        SkippedCount   = $counts.skipped
        NotRunCount    = $counts.not_run
        RetriedCount   = $totalRetries
    }

    Write-TINALog -Function 'Invoke-TINAPipeline' `
        -Status $(if ($report.Succeeded) { 'succeeded' } else { 'failed' }) `
        -Parameters @{ Name = $Name } -DurationMs $report.DurationMs `
        -Data ($counts + @{ retried = $totalRetries })

    $report
}

function Format-TINAPipelineReport {
    <#
    .SYNOPSIS
        Renders an Invoke-TINAPipeline report as human-readable text.
    .DESCRIPTION
        Presentation only — the report object stays the machine-facing truth.
        Accepts the report from the pipeline or via -Report.
    .PARAMETER Report
        The report object returned by Invoke-TINAPipeline.
    .EXAMPLE
        Invoke-TINAPipeline -Step $steps | Format-TINAPipelineReport
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory, ValueFromPipeline)]
        [pscustomobject]$Report
    )
    process {
        $icon = @{ succeeded = '✔'; failed = '✖'; skipped = '⊘'; not_run = '·' }
        $lines = [System.Collections.Generic.List[string]]::new()
        $overall = if ($Report.Succeeded) { 'SUCCEEDED' } else { 'FAILED' }
        $lines.Add("Pipeline '$($Report.PipelineName)' $overall in $([math]::Round($Report.DurationMs))ms")
        $lines.Add(("  {0} succeeded, {1} failed, {2} skipped, {3} not run, {4} retries" -f
            $Report.SucceededCount, $Report.FailedCount, $Report.SkippedCount,
            $Report.NotRunCount, $Report.RetriedCount))
        foreach ($s in $Report.Steps) {
            $line = "  $($icon[$s.Status]) $($s.Name) [$($s.Status)] $([math]::Round($s.DurationMs))ms, $($s.Attempts) attempt(s)"
            if ($s.Error) { $line += " — $($s.Error)" }
            $lines.Add($line)
        }
        $lines -join [Environment]::NewLine
    }
}

#endregion Pipeline

#region Jobs

function Start-TINAJob {
    <#
    .SYNOPSIS
        Starts a named TINA background job (thread job when available).
    .DESCRIPTION
        Launches ScriptBlock as a background job named 'TINA:<Name>' so
        Wait-TINAJob -All can find it. Prefers Start-ThreadJob (cheap,
        in-process) and falls back to Start-Job. The job runs in a fresh
        runspace/process: it does NOT inherit TINA module state — import
        TINA.psm1 inside the scriptblock if the job needs TINA functions.
    .PARAMETER Name
        Short job name, unique among currently running TINA jobs.
    .PARAMETER ScriptBlock
        Work to run in the background.
    .PARAMETER ArgumentList
        Values passed to the scriptblock's param() block / $args.
    .EXAMPLE
        $j = Start-TINAJob -Name pull-web -ScriptBlock { param($p) git -C $p pull } -ArgumentList 'C:\src\web'
    #>
    [CmdletBinding()]
    [OutputType([System.Management.Automation.Job])]
    param(
        [Parameter(Mandatory)]
        [string]$Name,

        [Parameter(Mandatory)]
        [scriptblock]$ScriptBlock,

        [object[]]$ArgumentList = @()
    )

    # Any NON-TERMINAL state holds the name. Matching on 'Running' alone races:
    # a job sits briefly in NotStarted before it starts, and a second call
    # landing in that window would see nothing running and start a duplicate.
    # Testing for the absence of a terminal state is also future-proof — it
    # needs no update if a new live state (Suspending, Disconnected, …) is
    # ever returned by the underlying job engine.
    $jobName = "TINA:$Name"
    $existing = Get-Job -Name $jobName -ErrorAction SilentlyContinue |
        Where-Object State -notin 'Completed', 'Failed', 'Stopped' |
        Select-Object -First 1
    if ($existing) {
        throw "Start-TINAJob: a job named '$Name' is already running (id $($existing.Id), state $($existing.State))."
    }

    $useThread = [bool](Get-Command Start-ThreadJob -ErrorAction SilentlyContinue)
    $job = if ($useThread) {
        Start-ThreadJob -Name $jobName -ScriptBlock $ScriptBlock -ArgumentList $ArgumentList
    }
    else {
        Start-Job -Name $jobName -ScriptBlock $ScriptBlock -ArgumentList $ArgumentList
    }

    Write-TINALog -Function 'Start-TINAJob' -Status started `
        -Parameters @{ Name = $Name } `
        -Data @{ job_id = $job.Id; kind = if ($useThread) { 'thread' } else { 'process' } }
    $job
}

function Wait-TINAJob {
    <#
    .SYNOPSIS
        Waits on TINA jobs, collects results fail-soft, and reports.
    .DESCRIPTION
        Bounded wait on the given jobs (or all 'TINA:*' jobs with -All).
        Jobs still running at timeout are stopped and reported as 'timeout'.
        One job's failure never blocks collection of the rest.
        Finished jobs are removed from the job table unless -Keep is set.
    .PARAMETER Job
        Job objects returned by Start-TINAJob.
    .PARAMETER All
        Collect every job whose name starts with 'TINA:'.
    .PARAMETER TimeoutSeconds
        Maximum total wait. Default 600.
    .PARAMETER Keep
        Leave collected jobs in the job table (for re-inspection).
    .EXAMPLE
        $report = Wait-TINAJob -All -TimeoutSeconds 120
        $report.Jobs | Format-Table Name, Status, DurationMs
    #>
    [CmdletBinding(DefaultParameterSetName = 'Explicit')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory, ParameterSetName = 'Explicit', ValueFromPipeline)]
        [System.Management.Automation.Job[]]$Job,

        [Parameter(Mandatory, ParameterSetName = 'All')]
        [switch]$All,

        [ValidateRange(1, 86400)]
        [int]$TimeoutSeconds = 600,

        [switch]$Keep
    )

    begin { $collected = [System.Collections.Generic.List[System.Management.Automation.Job]]::new() }
    process { if ($PSCmdlet.ParameterSetName -eq 'Explicit') { $collected.AddRange($Job) } }
    end {
        if ($All) {
            $collected.AddRange([System.Management.Automation.Job[]]@(
                Get-Job | Where-Object Name -like 'TINA:*'))
        }

        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        if ($collected.Count -gt 0) {
            $null = Wait-Job -Job $collected -Timeout $TimeoutSeconds -ErrorAction SilentlyContinue
        }

        $results = [System.Collections.Generic.List[pscustomobject]]::new()
        foreach ($j in $collected) {
            $name = $j.Name -replace '^TINA:', ''
            $status = $null
            $errText = $null

            if ($j.State -eq 'Running') {
                Stop-Job -Job $j
                $status = 'timeout'
                $errText = "still running after ${TimeoutSeconds}s; stopped"
            }

            $output = @()
            try { $output = @(Receive-Job -Job $j -ErrorAction Stop -Keep:$Keep) }
            catch {
                if (-not $status) { $status = 'failed'; $errText = $_.Exception.Message }
            }
            if (-not $status) {
                $status = if ($j.State -eq 'Failed') {
                    if (-not $errText) {
                        $errText = $j.ChildJobs.JobStateInfo.Reason.Message | Select-Object -First 1
                    }
                    'failed'
                } else { 'succeeded' }
            }

            $durMs = if ($j.PSBeginTime -and $j.PSEndTime) {
                ($j.PSEndTime - $j.PSBeginTime).TotalMilliseconds
            } else { 0.0 }

            if ($status -ne 'succeeded') {
                Write-TINALog -Function 'Wait-TINAJob' -Status failed `
                    -Parameters @{ Name = $name } -ErrorMessage $errText
            }
            $results.Add([pscustomobject]@{
                Name = $name; Status = $status; Output = $output
                Error = $errText; DurationMs = $durMs
            })

            if (-not $Keep) { Remove-Job -Job $j -Force -ErrorAction SilentlyContinue }
        }
        $sw.Stop()

        $counts = @{
            succeeded = @($results | Where-Object Status -eq 'succeeded').Count
            failed    = @($results | Where-Object Status -eq 'failed').Count
            timeout   = @($results | Where-Object Status -eq 'timeout').Count
        }
        $report = [pscustomobject]@{
            Succeeded      = ($counts.failed -eq 0 -and $counts.timeout -eq 0)
            DurationMs     = $sw.Elapsed.TotalMilliseconds
            Jobs           = @($results)
            SucceededCount = $counts.succeeded
            FailedCount    = $counts.failed
            TimeoutCount   = $counts.timeout
        }

        Write-TINALog -Function 'Wait-TINAJob' `
            -Status $(if ($report.Succeeded) { 'succeeded' } else { 'failed' }) `
            -DurationMs $report.DurationMs -Data $counts
        $report
    }
}

#endregion Jobs

#region Relay

function New-TINASkillScaffold {
    <#
    .SYNOPSIS
        Scaffolds a lifecycle Stage 1 script into a Stage 2 skill folder.
    .DESCRIPTION
        Creates relay/staging/<SkillName>/ containing a SKILL.md generated
        from relay/templates/SKILL-template.md and a scripts/ copy of the
        source script — ready for skill-creator to formalize and eval.
        Refuses to overwrite an existing staging folder (deliberate
        fail-fast: an in-progress draft must be deleted explicitly).
    .PARAMETER SkillName
        Kebab-case skill name; becomes the staging folder name.
    .PARAMETER ScriptPath
        Path to the proven ad hoc script to graduate.
    .PARAMETER Description
        One-line description for the SKILL.md frontmatter.
    .PARAMETER RelayRoot
        The relay/ directory. Defaults to <repo>/relay next to the TINA
        module folder. Override in tests.
    .EXAMPLE
        New-TINASkillScaffold -SkillName gh-pr-sweep -ScriptPath ./sweep.ps1 -Description 'Sweeps stale PRs via gh.'
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)]
        [ValidatePattern('^[a-z0-9][a-z0-9-]*$')]
        [string]$SkillName,

        [Parameter(Mandatory)]
        [string]$ScriptPath,

        [Parameter(Mandatory)]
        [string]$Description,

        [string]$RelayRoot = (Join-Path (Split-Path $script:TINAModuleRoot -Parent) 'relay')
    )

    if (-not (Test-Path -LiteralPath $ScriptPath -PathType Leaf)) {
        throw "New-TINASkillScaffold: script not found: $ScriptPath"
    }
    $target = Join-Path $RelayRoot 'staging' $SkillName
    if (Test-Path -LiteralPath $target) {
        throw "New-TINASkillScaffold: '$target' already exists. Delete it deliberately or choose another name."
    }
    $templatePath = Join-Path $RelayRoot 'templates' 'SKILL-template.md'
    if (-not (Test-Path -LiteralPath $templatePath)) {
        throw "New-TINASkillScaffold: template missing: $templatePath (expected at relay/templates/SKILL-template.md)."
    }

    Write-TINALog -Function 'New-TINASkillScaffold' -Status started `
        -Parameters @{ SkillName = $SkillName; ScriptPath = $ScriptPath }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    New-Item -ItemType Directory -Path (Join-Path $target 'scripts') -Force | Out-Null
    $scriptFile = Split-Path $ScriptPath -Leaf
    Copy-Item -LiteralPath $ScriptPath -Destination (Join-Path $target 'scripts' $scriptFile)

    $skillMd = (Get-Content -LiteralPath $templatePath -Raw).
        Replace('{{SKILL_NAME}}', $SkillName).
        Replace('{{DESCRIPTION}}', $Description).
        Replace('{{SCRIPT_FILE}}', $scriptFile).
        Replace('{{DATE}}', [datetime]::UtcNow.ToString('yyyy-MM-dd'))
    Set-Content -LiteralPath (Join-Path $target 'SKILL.md') -Value $skillMd -Encoding utf8

    $sw.Stop()
    Write-TINALog -Function 'New-TINASkillScaffold' -Status succeeded `
        -Parameters @{ SkillName = $SkillName } -DurationMs $sw.Elapsed.TotalMilliseconds

    [pscustomobject]@{
        SkillName = $SkillName
        Path      = $target
        SkillMd   = Join-Path $target 'SKILL.md'
        Script    = Join-Path $target 'scripts' $scriptFile
    }
}

function Register-TINABakedFunction {
    <#
    .SYNOPSIS
        Records provenance for a skill baked into TINA.psm1 (lifecycle 2→3).
    .DESCRIPTION
        The mechanical half of the relay's proof bar. Verifies the baked
        function exists and eval evidence exists on disk, then copies the
        skill into TINA/skills-source/<FunctionName>/ and writes
        provenance.json. Throws on any missing precondition — deliberate
        fail-fast: no evidence, no bake. Re-registering overwrites the copy
        but preserves first_baked_at.
    .PARAMETER FunctionName
        The exported TINA function the skill's logic became.
    .PARAMETER SkillPath
        The skill folder (must contain SKILL.md) the function was baked from.
    .PARAMETER EvalEvidencePath
        Path to skill-creator's eval loop output that cleared the gate.
    .PARAMETER Notes
        Why this function exists; quirks; scope. Free text.
    .PARAMETER DestinationRoot
        skills-source directory. Defaults to <module>/skills-source. Override in tests.
    .EXAMPLE
        Register-TINABakedFunction -FunctionName Invoke-TINAPrSweep -SkillPath ./relay/staging/gh-pr-sweep -EvalEvidencePath ./evals/gh-pr-sweep-run3.json -Notes 'Sweeps stale PRs.'
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)]
        [string]$FunctionName,

        [Parameter(Mandatory)]
        [string]$SkillPath,

        [Parameter(Mandatory)]
        [string]$EvalEvidencePath,

        [string]$Notes = '',

        [string]$DestinationRoot = (Join-Path $script:TINAModuleRoot 'skills-source')
    )

    if (-not (Get-Command -Name $FunctionName -Module (Get-Module |
            Where-Object Path -eq (Join-Path $script:TINAModuleRoot 'TINA.psm1')).Name `
            -ErrorAction SilentlyContinue)) {
        throw "Register-TINABakedFunction: '$FunctionName' is not an exported TINA function. Bake first, register second."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $SkillPath 'SKILL.md'))) {
        throw "Register-TINABakedFunction: '$SkillPath' has no SKILL.md — not a skill folder."
    }
    if (-not (Test-Path -LiteralPath $EvalEvidencePath)) {
        throw "Register-TINABakedFunction: eval evidence not found at '$EvalEvidencePath'. The formal eval loop is mandatory — no evidence, no bake."
    }

    Write-TINALog -Function 'Register-TINABakedFunction' -Status started `
        -Parameters @{ FunctionName = $FunctionName; SkillPath = $SkillPath }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    # Best-effort commit capture — dogfoods Invoke-TINAProcess.
    $gitCommit = 'unknown'
    try {
        $git = Invoke-TINAProcess -FilePath git -ArgumentList 'rev-parse', 'HEAD' `
            -WorkingDirectory (Split-Path $script:TINAModuleRoot -Parent) -TimeoutSeconds 30
        if ($git.Succeeded) { $gitCommit = $git.StdOut.Trim() }
    }
    catch { }   # git absent: provenance must not block on VCS state

    $dest = Join-Path $DestinationRoot $FunctionName
    $now = [datetime]::UtcNow.ToString('o')
    $firstBakedAt = $now
    $provPath = Join-Path $dest 'provenance.json'
    if (Test-Path -LiteralPath $provPath) {
        try { $firstBakedAt = (Get-Content -LiteralPath $provPath -Raw | ConvertFrom-Json).first_baked_at }
        catch { }
    }

    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
    New-Item -ItemType Directory -Path $dest -Force | Out-Null
    Copy-Item -Path (Join-Path $SkillPath '*') -Destination $dest -Recurse

    $provenance = [ordered]@{
        function           = $FunctionName
        skill              = Split-Path $SkillPath -Leaf
        skill_path_at_bake = (Resolve-Path -LiteralPath $SkillPath).Path
        eval_evidence      = (Resolve-Path -LiteralPath $EvalEvidencePath).Path
        first_baked_at     = $firstBakedAt
        baked_at           = $now
        git_commit         = $gitCommit
        notes              = $Notes
        grounding_ref      = 'relay/RELAY.md — Lifecycle Stage 2 -> 3'
    }
    $provenance | ConvertTo-Json | Set-Content -LiteralPath $provPath -Encoding utf8

    $sw.Stop()
    Write-TINALog -Function 'Register-TINABakedFunction' -Status succeeded `
        -Parameters @{ FunctionName = $FunctionName } -DurationMs $sw.Elapsed.TotalMilliseconds `
        -Data @{ git_commit = $gitCommit }

    [pscustomobject]$provenance
}

function Get-TINAProvenance {
    <#
    .SYNOPSIS
        Lists provenance records for every baked TINA function.
    .DESCRIPTION
        Reads skills-source/*/provenance.json. Corrupt records are skipped
        with a warning. Functions without a record are bootstrap
        infrastructure (the bootstrap scaffold itself); anything else missing a record
        is a lifecycle violation. Pure getter — does not log.
    .PARAMETER DestinationRoot
        skills-source directory. Defaults to <module>/skills-source.
    .EXAMPLE
        Get-TINAProvenance | Format-Table function, skill, baked_at, git_commit
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject[]])]
    param(
        [string]$DestinationRoot = (Join-Path $script:TINAModuleRoot 'skills-source')
    )

    if (-not (Test-Path -LiteralPath $DestinationRoot)) { return @() }
    $records = foreach ($file in Get-ChildItem -LiteralPath $DestinationRoot -Recurse -Filter 'provenance.json') {
        try { Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json }
        catch { Write-Warning "Get-TINAProvenance: skipping corrupt record: $($file.FullName)" }
    }
    @($records)
}

#endregion Relay

#region Discovery

function Update-TINAUserGuidance {
    <#
    .SYNOPSIS
        Creates or refreshes TINA's managed block in the user-level CLAUDE.md.
    .DESCRIPTION
        Makes TINA discoverable to Claude Code sessions in ANY project, not
        just this repo — a project CLAUDE.md only reaches sessions whose
        working directory is inside it.

        Ownership is limited to a delimited block:

            <!-- TINA:BEGIN ... -->  ...managed...  <!-- TINA:END -->

        Everything outside those markers is preserved byte-for-byte. If the
        file does not exist it is created containing only the block. Running
        this repeatedly is idempotent — the block is replaced in place, never
        appended, so the file cannot grow without bound.

        The block is REGENERATED from current module state (module path plus
        the graduated functions in skills-source/), so it accumulates exactly
        as TINA accumulates. It is deliberately terse: this file loads into
        every session on the machine, so every line is a standing context cost.
    .PARAMETER Path
        Target CLAUDE.md. Defaults to ~/.claude/CLAUDE.md. Override in tests.
    .PARAMETER WhatIfPreview
        Return the block that WOULD be written, without touching the file.
    .EXAMPLE
        Update-TINAUserGuidance -WhatIfPreview | Select-Object -ExpandProperty Block
    .EXAMPLE
        Update-TINAUserGuidance
        # Creates or refreshes ~/.claude/CLAUDE.md, preserving other content.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [string]$Path = (Join-Path $HOME '.claude' 'CLAUDE.md'),
        [switch]$WhatIfPreview
    )

    $begin = '<!-- TINA:BEGIN — managed by Update-TINAUserGuidance; edits inside are overwritten -->'
    $end   = '<!-- TINA:END -->'

    $repoRoot = Split-Path $script:TINAModuleRoot -Parent
    $modulePath = Join-Path $script:TINAModuleRoot 'TINA.psm1'
    $guide = Join-Path $repoRoot 'USER-GUIDE.md'

    $graduated = @(Get-TINAProvenance | Sort-Object function)
    $gradLines = if ($graduated.Count) {
        ($graduated | ForEach-Object { "  - ``$($_.function)`` — from the ``$($_.skill)`` skill." }) -join "`n"
    } else {
        '  - (none yet — bake one via the relay: see RELAY.md)'
    }

    $block = @"
$begin
## TINA — orchestration toolbox (v$($script:TINAVersion))

TINA wraps external CLI tools with capture, timeout, retry, and structured
logging. Prefer it over hand-rolling process handling, timing, or exit-code
capture.

- **Module:** ``$modulePath``
- **Import needs pwsh 7+.** Claude Code's PowerShell tool is Windows
  PowerShell 5.1 and will reject the module's ``#Requires -Version 7.0``.
  That failure reads like a path error but is not one — do not retry path
  variants. Route through pwsh instead:
  ``& pwsh -NoProfile -ExecutionPolicy Bypass -File <script.ps1>``
  (From Bash use Windows-style paths; ``pwsh`` will not resolve ``/c/...``.)
- **Core functions:** ``Invoke-TINAProcess`` (one CLI call, retry/timeout),
  ``Invoke-TINAPipeline`` (ordered steps, fail-soft, end-of-run report),
  ``Start-TINAJob``/``Wait-TINAJob`` (parallel), ``Get-TINALog`` (what happened).
- **Graduated capabilities:**
$gradLines
- **Full guide:** ``$guide``
$end
"@

    if ($WhatIfPreview) {
        return [pscustomobject]@{
            Path = $Path; Block = $block; GraduatedCount = $graduated.Count
            Created = $false; Updated = $false; Preview = $true
        }
    }

    Write-TINALog -Function 'Update-TINAUserGuidance' -Status started `
        -Parameters @{ Path = $Path; Graduated = $graduated.Count }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    $created = $false
    $existing = ''
    if (Test-Path -LiteralPath $Path) {
        $existing = Get-Content -LiteralPath $Path -Raw
        if ($null -eq $existing) { $existing = '' }
    }
    else {
        $dir = Split-Path $Path -Parent
        if ($dir -and -not (Test-Path -LiteralPath $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
        $created = $true
    }

    # Replace an existing managed block in place; otherwise append one.
    $pattern = [regex]::Escape($begin) + '.*?' + [regex]::Escape($end)
    $hadBlock = [regex]::IsMatch($existing, $pattern, 'Singleline')
    $content = if ($hadBlock) {
        [regex]::Replace($existing, $pattern, { $block }, 'Singleline')
    }
    elseif ([string]::IsNullOrWhiteSpace($existing)) { $block }
    else { $existing.TrimEnd() + "`n`n" + $block }

    Set-Content -LiteralPath $Path -Value $content -Encoding utf8 -NoNewline:$false

    $sw.Stop()
    Write-TINALog -Function 'Update-TINAUserGuidance' -Status succeeded `
        -Parameters @{ Path = $Path } -DurationMs $sw.Elapsed.TotalMilliseconds `
        -Data @{ created = $created; replaced_block = $hadBlock; graduated = $graduated.Count }

    [pscustomobject]@{
        Path           = $Path
        Block          = $block
        GraduatedCount = $graduated.Count
        Created        = $created
        Updated        = $hadBlock
        Preview        = $false
    }
}

#endregion Discovery

Export-ModuleMember -Function @(
    'Get-TINAInfo'
    'Write-TINALog'
    'Get-TINALog'
    'Get-TINALogRoot'
    'Set-TINALogRoot'
    'Invoke-TINAProcess'
    'Invoke-TINAPipeline'
    'Format-TINAPipelineReport'
    'Start-TINAJob'
    'Wait-TINAJob'
    'New-TINASkillScaffold'
    'Register-TINABakedFunction'
    'Get-TINAProvenance'
    'Update-TINAUserGuidance'
)