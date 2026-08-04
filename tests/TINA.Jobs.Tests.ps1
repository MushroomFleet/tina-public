#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')
}

Describe 'Start-TINAJob / Wait-TINAJob' {
    AfterEach {
        Get-Job | Where-Object Name -like 'TINA:*' |
            ForEach-Object { Stop-Job $_ -ErrorAction SilentlyContinue; Remove-Job $_ -Force -ErrorAction SilentlyContinue }
    }

    It 'runs jobs in parallel and collects their output' {
        $j1 = Start-TINAJob -Name one -ScriptBlock { param($x) $x * 2 } -ArgumentList 21
        $j2 = Start-TINAJob -Name two -ScriptBlock { 'hello' }
        $r = Wait-TINAJob -Job $j1, $j2 -TimeoutSeconds 60
        $r.Succeeded | Should -BeTrue
        ($r.Jobs | Where-Object Name -eq 'one').Output | Should -Contain 42
        ($r.Jobs | Where-Object Name -eq 'two').Output | Should -Contain 'hello'
    }

    It 'reports a throwing job as failed without blocking the others (fail-soft)' {
        $a = Start-TINAJob -Name good -ScriptBlock { 'fine' }
        $b = Start-TINAJob -Name bad  -ScriptBlock { throw 'jobsplosion' }
        $r = Wait-TINAJob -Job $a, $b -TimeoutSeconds 60
        $r.Succeeded   | Should -BeFalse
        $r.FailedCount | Should -Be 1
        ($r.Jobs | Where-Object Name -eq 'bad').Error  | Should -Match 'jobsplosion'
        ($r.Jobs | Where-Object Name -eq 'good').Status | Should -Be 'succeeded'
    }

    It 'stops and reports jobs that outlive the timeout' {
        $j = Start-TINAJob -Name sleeper -ScriptBlock { Start-Sleep 120 }
        $r = Wait-TINAJob -Job $j -TimeoutSeconds 2
        $r.TimeoutCount | Should -Be 1
        ($r.Jobs[0]).Status | Should -Be 'timeout'
    }

    It 'refuses a duplicate name while the first is still running' {
        $null = Start-TINAJob -Name dup -ScriptBlock { Start-Sleep 30 }
        { Start-TINAJob -Name dup -ScriptBlock { 1 } } | Should -Throw '*already running*'
    }

    It 'refuses a duplicate name in the window before the first job starts' {
        # Regression: the guard used to match State -eq 'Running' only. A job
        # sits in NotStarted for a moment after Start-ThreadJob returns, so a
        # duplicate submitted inside that window saw nothing running and was
        # allowed through — two live jobs sharing one name. It surfaced once
        # in ~5 full-suite runs and never in isolation, because suite load is
        # what widens the window.
        #
        # No sleep in the payload here: the point is to collide with startup,
        # not with execution. Repeating tightly is what makes the race likely.
        $caught = 0
        $iterations = 15
        for ($i = 1; $i -le $iterations; $i++) {
            $name = "race$i"
            $null = Start-TINAJob -Name $name -ScriptBlock { Start-Sleep 5 }
            try { $null = Start-TINAJob -Name $name -ScriptBlock { 1 } }
            catch { $caught++ }
        }
        $caught | Should -Be $iterations -Because 'every duplicate must be refused regardless of the first job''s startup state'
    }

    It 'allows reusing the name of a job that has finished' {
        # The flip side of the broader guard: only NON-terminal states may
        # hold a name, or a completed job left in the table would block reuse.
        $j = Start-TINAJob -Name recycled -ScriptBlock { 'first' }
        $null = Wait-TINAJob -Job $j -TimeoutSeconds 60 -Keep
        { Start-TINAJob -Name recycled -ScriptBlock { 'second' } } | Should -Not -Throw
    }

    It 'collects all TINA jobs with -All and ignores foreign jobs' {
        $null = Start-TINAJob -Name mine -ScriptBlock { 'tina' }
        $foreign = Start-Job -Name 'NotTina' -ScriptBlock { 'other' }
        try {
            $r = Wait-TINAJob -All -TimeoutSeconds 60
            $r.Jobs.Name | Should -Contain 'mine'
            $r.Jobs.Name | Should -Not -Contain 'NotTina'
        }
        finally { Stop-Job $foreign -ErrorAction SilentlyContinue; Remove-Job $foreign -Force }
    }

    It 'returns an empty successful report when -All finds nothing' {
        $r = Wait-TINAJob -All -TimeoutSeconds 5
        $r.Succeeded | Should -BeTrue
        @($r.Jobs)   | Should -HaveCount 0
    }

    It 'removes collected jobs unless -Keep is set' {
        $j = Start-TINAJob -Name fleeting -ScriptBlock { 1 }
        $null = Wait-TINAJob -Job $j -TimeoutSeconds 60
        Get-Job -Name 'TINA:fleeting' -ErrorAction SilentlyContinue | Should -BeNullOrEmpty
    }
}
