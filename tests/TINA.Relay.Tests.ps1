#Requires -Version 7.0

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    Set-TINALogRoot -Path (Join-Path $TestDrive 'logs')

    # Isolated relay root with a copy of the real template
    $script:RelayRoot = Join-Path $TestDrive 'relay'
    New-Item -ItemType Directory -Path (Join-Path $script:RelayRoot 'templates') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $script:RelayRoot 'staging') -Force | Out-Null
    Copy-Item (Join-Path $PSScriptRoot '..' 'relay' 'templates' 'SKILL-template.md') `
        -Destination (Join-Path $script:RelayRoot 'templates')

    $script:ScriptPath = Join-Path $TestDrive 'do-thing.ps1'
    Set-Content -Path $script:ScriptPath -Value 'param($x) Write-Output $x'
}

Describe 'New-TINASkillScaffold' {
    It 'creates SKILL.md and scripts/ with placeholders filled' {
        $r = New-TINASkillScaffold -SkillName 'do-thing' -ScriptPath $script:ScriptPath `
            -Description 'Does the thing.' -RelayRoot $script:RelayRoot
        $r.SkillMd | Should -Exist
        $r.Script  | Should -Exist
        $md = Get-Content -LiteralPath $r.SkillMd -Raw
        $md | Should -Match 'name: do-thing'
        $md | Should -Match 'Does the thing\.'
        $md | Should -Match 'scripts/do-thing\.ps1'
        $md | Should -Not -Match '\{\{'
    }

    It 'refuses to overwrite an existing staging folder' {
        { New-TINASkillScaffold -SkillName 'do-thing' -ScriptPath $script:ScriptPath `
            -Description 'x' -RelayRoot $script:RelayRoot } | Should -Throw '*already exists*'
    }

    It 'rejects a missing source script' {
        { New-TINASkillScaffold -SkillName 'ghost' -ScriptPath (Join-Path $TestDrive 'nope.ps1') `
            -Description 'x' -RelayRoot $script:RelayRoot } | Should -Throw '*not found*'
    }

    It 'rejects a non-kebab-case name' {
        { New-TINASkillScaffold -SkillName 'Bad Name' -ScriptPath $script:ScriptPath `
            -Description 'x' -RelayRoot $script:RelayRoot } | Should -Throw
    }
}

Describe 'Register-TINABakedFunction / Get-TINAProvenance' {
    BeforeAll {
        $script:SkillsRoot = Join-Path $TestDrive 'skills-source'
        # Scaffold a fresh skill here: TestDrive removes files (not dirs)
        # created inside other Describe blocks, so do not depend on the
        # 'do-thing' artifacts from the scaffold Describe.
        $script:SkillPath = (New-TINASkillScaffold -SkillName 'bake-thing' `
            -ScriptPath $script:ScriptPath -Description 'Bake test.' `
            -RelayRoot $script:RelayRoot).Path
        $script:Evidence = Join-Path $TestDrive 'eval-report.json'
        Set-Content -Path $script:Evidence -Value '{"trigger_rate": 1.0}'
    }

    It 'refuses a function that is not exported from TINA' {
        { Register-TINABakedFunction -FunctionName 'Invoke-TINANonsense' `
            -SkillPath $script:SkillPath -EvalEvidencePath $script:Evidence `
            -DestinationRoot $script:SkillsRoot } | Should -Throw '*not an exported*'
    }

    It 'refuses missing eval evidence (no evidence, no bake)' {
        { Register-TINABakedFunction -FunctionName 'Get-TINAInfo' `
            -SkillPath $script:SkillPath -EvalEvidencePath (Join-Path $TestDrive 'no-eval.json') `
            -DestinationRoot $script:SkillsRoot } | Should -Throw '*mandatory*'
    }

    It 'refuses a folder without SKILL.md' {
        $bare = Join-Path $TestDrive 'not-a-skill'
        New-Item -ItemType Directory -Path $bare -Force | Out-Null
        { Register-TINABakedFunction -FunctionName 'Get-TINAInfo' `
            -SkillPath $bare -EvalEvidencePath $script:Evidence `
            -DestinationRoot $script:SkillsRoot } | Should -Throw '*SKILL.md*'
    }

    It 'registers provenance with all schema fields' {
        $p = Register-TINABakedFunction -FunctionName 'Get-TINAInfo' `
            -SkillPath $script:SkillPath -EvalEvidencePath $script:Evidence `
            -Notes 'test bake' -DestinationRoot $script:SkillsRoot
        $p.function       | Should -Be 'Get-TINAInfo'
        $p.skill          | Should -Be 'bake-thing'
        $p.first_baked_at | Should -Not -BeNullOrEmpty
        $p.grounding_ref  | Should -Not -BeNullOrEmpty
        Join-Path $script:SkillsRoot 'Get-TINAInfo' 'SKILL.md'        | Should -Exist
        Join-Path $script:SkillsRoot 'Get-TINAInfo' 'provenance.json' | Should -Exist
    }

    It 'preserves first_baked_at across re-bakes' {
        $before = (Get-TINAProvenance -DestinationRoot $script:SkillsRoot |
            Where-Object function -eq 'Get-TINAInfo').first_baked_at
        Start-Sleep -Milliseconds 50
        $p2 = Register-TINABakedFunction -FunctionName 'Get-TINAInfo' `
            -SkillPath $script:SkillPath -EvalEvidencePath $script:Evidence `
            -DestinationRoot $script:SkillsRoot
        $p2.first_baked_at | Should -Be $before
        $p2.baked_at       | Should -Not -Be $before
    }

    It 'Get-TINAProvenance lists records and skips corrupt ones' {
        $corrupt = Join-Path $script:SkillsRoot 'Broken-Fn'
        New-Item -ItemType Directory -Path $corrupt -Force | Out-Null
        Set-Content -Path (Join-Path $corrupt 'provenance.json') -Value '{ not json'
        $records = Get-TINAProvenance -DestinationRoot $script:SkillsRoot -WarningAction SilentlyContinue
        @($records | Where-Object function -eq 'Get-TINAInfo') | Should -HaveCount 1
    }

    It 'returns empty for a missing skills-source directory' {
        @(Get-TINAProvenance -DestinationRoot (Join-Path $TestDrive 'void')) | Should -HaveCount 0
    }
}
