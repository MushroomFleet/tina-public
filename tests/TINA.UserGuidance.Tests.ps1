#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')
    # Every test targets $TestDrive — never the real ~/.claude/CLAUDE.md.
    $script:Target = Join-Path $TestDrive 'fake-home' '.claude' 'CLAUDE.md'
}

Describe 'Update-TINAUserGuidance' {

    It 'previews without creating anything' {
        $p = Join-Path $TestDrive 'preview-only' 'CLAUDE.md'
        $r = Update-TINAUserGuidance -Path $p -WhatIfPreview
        $r.Preview | Should -BeTrue
        $r.Block   | Should -Match 'TINA:BEGIN'
        $p         | Should -Not -Exist
    }

    It 'creates the file and parent directory when absent' {
        $r = Update-TINAUserGuidance -Path $script:Target
        $r.Created        | Should -BeTrue
        $r.Updated        | Should -BeFalse
        $script:Target    | Should -Exist
        $c = Get-Content -LiteralPath $script:Target -Raw
        $c | Should -Match 'TINA:BEGIN'
        $c | Should -Match 'TINA:END'
    }

    It 'includes the module path and the pwsh invocation rule' {
        $c = Get-Content -LiteralPath $script:Target -Raw
        $c | Should -Match 'TINA\.psm1'
        $c | Should -Match 'pwsh'
        $c | Should -Match '#Requires -Version 7\.0'
    }

    It 'lists graduated capabilities from provenance' {
        $c = Get-Content -LiteralPath $script:Target -Raw
        # Whatever this repo has actually graduated (or "none yet" on a clean
        # checkout) -- resolved dynamically so this test carries no hardcoded
        # capability name of its own.
        $graduates = @(Get-TINAProvenance)
        if ($graduates.Count -gt 0) {
            $c | Should -Match ([regex]::Escape($graduates[0].function))
        } else {
            $c | Should -Match 'none yet'
        }
    }

    It 'is idempotent — second run replaces, never appends' {
        $before = Get-Content -LiteralPath $script:Target -Raw
        $r = Update-TINAUserGuidance -Path $script:Target
        $r.Created | Should -BeFalse
        $r.Updated | Should -BeTrue          # found and replaced an existing block
        $after = Get-Content -LiteralPath $script:Target -Raw
        ([regex]::Matches($after, 'TINA:BEGIN')).Count | Should -Be 1
        ([regex]::Matches($after, 'TINA:END')).Count   | Should -Be 1
        $after.Length | Should -BeLessOrEqual ($before.Length + 5)
    }

    It 'PRESERVES pre-existing user content outside the block' {
        $p = Join-Path $TestDrive 'existing' 'CLAUDE.md'
        New-Item -ItemType Directory -Path (Split-Path $p -Parent) -Force | Out-Null
        $mine = "# My personal instructions`n`nAlways use British spelling.`nNever touch prod."
        Set-Content -LiteralPath $p -Value $mine

        $null = Update-TINAUserGuidance -Path $p
        $c = Get-Content -LiteralPath $p -Raw
        $c | Should -Match 'My personal instructions'
        $c | Should -Match 'British spelling'
        $c | Should -Match 'Never touch prod'
        $c | Should -Match 'TINA:BEGIN'
    }

    It 'preserves surrounding content across repeated runs' {
        $p = Join-Path $TestDrive 'sandwich' 'CLAUDE.md'
        New-Item -ItemType Directory -Path (Split-Path $p -Parent) -Force | Out-Null
        Set-Content -LiteralPath $p -Value "TOP MARKER`n`n<!-- TINA:BEGIN — managed by Update-TINAUserGuidance; edits inside are overwritten -->`nstale`n<!-- TINA:END -->`n`nBOTTOM MARKER"

        $null = Update-TINAUserGuidance -Path $p
        $null = Update-TINAUserGuidance -Path $p
        $c = Get-Content -LiteralPath $p -Raw
        $c | Should -Match 'TOP MARKER'
        $c | Should -Match 'BOTTOM MARKER'
        $c | Should -Not -Match 'stale'
        ([regex]::Matches($c, 'TINA:BEGIN')).Count | Should -Be 1
    }

    It 'stays small — it loads into every session on the machine' {
        $r = Update-TINAUserGuidance -Path $script:Target
        $r.Block.Length | Should -BeLessThan 2000
    }

    It 'logs started and terminal events' {
        $null = Update-TINAUserGuidance -Path $script:Target
        $e = Get-TINALog -Function 'Update-TINAUserGuidance' -Status succeeded | Select-Object -Last 1
        $e.data.replaced_block | Should -BeTrue
        $e.duration_ms         | Should -BeGreaterOrEqual 0
    }
}
