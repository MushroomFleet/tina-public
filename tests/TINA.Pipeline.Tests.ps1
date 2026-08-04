#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')
}

Describe 'Invoke-TINAPipeline' {
    It 'runs all steps and reports success' {
        $r = Invoke-TINAPipeline -Name t1 -Step @(
            @{ Name = 'a'; Run = { 1 } }
            @{ Name = 'b'; Run = { 2 } }
        )
        $r.Succeeded      | Should -BeTrue
        $r.SucceededCount | Should -Be 2
        $r.Steps[1].Output | Should -Be 2
    }

    It 'continues past a non-critical failure (fail-soft)' {
        $r = Invoke-TINAPipeline -Name t2 -Step @(
            @{ Name = 'boom'; Run = { throw 'kaput' } }
            @{ Name = 'after'; Run = { 'ran' } }
        )
        $r.Succeeded              | Should -BeFalse
        $r.Steps[0].Status        | Should -Be 'failed'
        $r.Steps[0].Error         | Should -Match 'kaput'
        $r.Steps[1].Status        | Should -Be 'succeeded'
    }

    It 'halts remaining steps after a critical failure' {
        $r = Invoke-TINAPipeline -Name t3 -Step @(
            @{ Name = 'gate'; Run = { throw 'no' }; Critical = $true }
            @{ Name = 'later'; Run = { 'never' } }
        )
        $r.Steps[1].Status | Should -Be 'not_run'
        $r.NotRunCount     | Should -Be 1
    }

    It 'retries a flaky scriptblock step until it succeeds' {
        $script:flaky = 0
        $r = Invoke-TINAPipeline -Name t4 -Step @(
            @{ Name = 'flaky'; RetryCount = 3; RetryDelaySeconds = 0.1
               Run = { $script:flaky++; if ($script:flaky -lt 3) { throw 'not yet' }; 'ok' } }
        )
        $r.Succeeded             | Should -BeTrue
        $r.Steps[0].Attempts     | Should -Be 3
        $r.RetriedCount          | Should -Be 2
    }

    It 'skips steps marked Skip and counts them' {
        $r = Invoke-TINAPipeline -Name t5 -Step @(
            @{ Name = 'maybe'; Run = { 1 }; Skip = $true }
            @{ Name = 'always'; Run = { 2 } }
        )
        $r.Steps[0].Status | Should -Be 'skipped'
        $r.SkippedCount    | Should -Be 1
        $r.Succeeded       | Should -BeTrue
    }

    It 'runs process steps through Invoke-TINAProcess' {
        $r = Invoke-TINAPipeline -Name t6 -Step @(
            @{ Name = 'proc'; FilePath = 'pwsh'
               ArgumentList = '-NoProfile', '-Command', 'Write-Output fromproc' }
        )
        $r.Succeeded            | Should -BeTrue
        $r.Steps[0].Output.StdOut | Should -Match 'fromproc'
    }

    It 'rejects malformed definitions before running anything' {
        { Invoke-TINAPipeline -Step @(@{ Run = { 1 } }) }                       | Should -Throw '*Name*'
        { Invoke-TINAPipeline -Step @(@{ Name = 'x' }) }                        | Should -Throw '*exactly one*'
        { Invoke-TINAPipeline -Step @(@{ Name = 'x'; Run = { 1 } }, @{ Name = 'x'; Run = { 1 } }) } |
            Should -Throw '*duplicate*'
    }

    It 'logs a terminal pipeline event with counts' {
        $null = Invoke-TINAPipeline -Name t7 -Step @(@{ Name = 'one'; Run = { 1 } })
        $e = Get-TINALog -Function 'Invoke-TINAPipeline' -Status succeeded | Select-Object -Last 1
        $e.data.succeeded | Should -Be 1
        $e.data.failed    | Should -Be 0
    }
}

Describe 'Format-TINAPipelineReport' {
    It 'renders overall result, counts, and per-step lines' {
        $text = Invoke-TINAPipeline -Name fmt -Step @(
            @{ Name = 'good'; Run = { 1 } }
            @{ Name = 'bad'; Run = { throw 'x' } }
        ) | Format-TINAPipelineReport
        $text | Should -Match "Pipeline 'fmt' FAILED"
        $text | Should -Match '1 succeeded, 1 failed'
        $text | Should -Match 'good \[succeeded\]'
        $text | Should -Match 'bad \[failed\]'
    }
}
