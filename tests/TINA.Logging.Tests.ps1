#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')
}

Describe 'Write-TINALog / Get-TINALog' {
    It 'writes a well-formed JSONL event with required fields' {
        Write-TINALog -Function 'Test-Fn' -Status started -Parameters @{ Alpha = 1 }
        $e = Get-TINALog -Function 'Test-Fn' -Status started | Select-Object -Last 1
        $e.timestamp | Should -Match '^\d{4}-\d{2}-\d{2}T'
        $e.function  | Should -Be 'Test-Fn'
        $e.status    | Should -Be 'started'
        $e.parameters.Alpha | Should -Be '1'
    }

    It 'records duration, error, and data fields' {
        Write-TINALog -Function 'Test-Fn' -Status failed -DurationMs 12.345 `
            -ErrorMessage 'boom' -Data @{ exit_code = 3 }
        $e = Get-TINALog -Function 'Test-Fn' -Status failed | Select-Object -Last 1
        $e.duration_ms   | Should -Be 12.35
        $e.error         | Should -Be 'boom'
        $e.data.exit_code | Should -Be 3
    }

    It 'redacts secret-shaped parameter names' {
        Write-TINALog -Function 'Test-Fn' -Status started `
            -Parameters @{ ApiKey = 'hunter2'; GithubToken = 'gho_x'; Plain = 'ok' }
        $e = Get-TINALog -Function 'Test-Fn' | Select-Object -Last 1
        $e.parameters.ApiKey      | Should -Be '[REDACTED]'
        $e.parameters.GithubToken | Should -Be '[REDACTED]'
        $e.parameters.Plain       | Should -Be 'ok'
    }

    It 'truncates oversized parameter values' {
        Write-TINALog -Function 'Test-Fn' -Status started -Parameters @{ Big = ('x' * 2000) }
        $e = Get-TINALog -Function 'Test-Fn' | Select-Object -Last 1
        $e.parameters.Big.Length | Should -BeLessThan 600
        $e.parameters.Big        | Should -Match 'truncated'
    }

    It 'returns empty for a date with no log file' {
        @(Get-TINALog -Date ([datetime]::UtcNow.AddDays(-365))) | Should -HaveCount 0
    }

    It 'skips malformed lines instead of failing' {
        $file = Join-Path (Get-TINALogRoot) ([datetime]::UtcNow.ToString('yyyy-MM-dd') + '.jsonl')
        Add-Content -LiteralPath $file -Value 'not json at all {'
        { Get-TINALog -WarningAction SilentlyContinue } | Should -Not -Throw
    }

    It 'survives concurrent writers (mutex serialization)' {
        $module = Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1'
        $logRoot = Get-TINALogRoot
        1..4 | ForEach-Object -Parallel {
            Import-Module $using:module -Force
            Set-TINALogRoot -Path $using:logRoot
            foreach ($i in 1..25) {
                Write-TINALog -Function 'Parallel-Fn' -Status started -Data @{ writer = $using:_; i = $i }
            }
        } -ThrottleLimit 4
        @(Get-TINALog -Function 'Parallel-Fn') | Should -HaveCount 100
    }
}
