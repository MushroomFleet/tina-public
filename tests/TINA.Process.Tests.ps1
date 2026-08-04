#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')
}

Describe 'Invoke-TINAProcess' {
    It 'captures stdout and succeeds on exit 0' {
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'Write-Output hello')
        $r.Succeeded | Should -BeTrue
        $r.ExitCode  | Should -Be 0
        $r.StdOut    | Should -Match 'hello'
        $r.Attempts  | Should -Be 1
    }

    It 'captures stderr and fails soft on non-zero exit' {
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', '[Console]::Error.WriteLine("bad"); exit 7')
        $r.Succeeded | Should -BeFalse
        $r.ExitCode  | Should -Be 7
        $r.StdErr    | Should -Match 'bad'
    }

    It 'honors SuccessExitCodes' {
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'exit 1') -SuccessExitCodes 0, 1
        $r.Succeeded | Should -BeTrue
    }

    It 'retries with the configured count and logs retried events' {
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'exit 1') `
            -RetryCount 2 -RetryDelaySeconds 0.1
        $r.Attempts | Should -Be 3
        @(Get-TINALog -Function 'Invoke-TINAProcess' -Status retried) | Should -HaveCount 2
    }

    It 'times out and kills the process' {
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'Start-Sleep 60') -TimeoutSeconds 2
        $r.TimedOut  | Should -BeTrue
        $r.Succeeded | Should -BeFalse
        $r.ExitCode  | Should -BeNullOrEmpty
        $r.DurationMs | Should -BeLessThan 30000
    }

    It 'throws immediately for a missing executable (documented fail-fast)' {
        { Invoke-TINAProcess 'no-such-tool-xyz' } | Should -Throw '*not found*'
    }

    It 'throws on failure when -ThrowOnFailure is set' {
        { Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'exit 2') -ThrowOnFailure } |
            Should -Throw
    }

    It 'writes started and terminal log events with duration and data' {
        $null = Invoke-TINAProcess pwsh @('-NoProfile', '-Command', 'exit 0')
        $done = Get-TINALog -Function 'Invoke-TINAProcess' -Status succeeded | Select-Object -Last 1
        $done.duration_ms    | Should -BeGreaterThan 0
        $done.data.exit_code | Should -Be 0
        $done.data.attempts  | Should -Be 1
    }

    It 'passes arguments with spaces intact' {
        # -File is required here: -Command joins trailing args into the command
        # string instead of passing them as $args.
        $echoScript = Join-Path $TestDrive 'echo-arg.ps1'
        Set-Content -LiteralPath $echoScript -Value 'Write-Output $args[0]'
        $r = Invoke-TINAProcess pwsh @('-NoProfile', '-File', $echoScript, 'two words')
        $r.StdOut.Trim() | Should -Be 'two words'
    }
}
