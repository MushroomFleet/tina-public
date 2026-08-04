#Requires -Version 7.0

BeforeAll {
    $ModulePath = Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1'
    Import-Module $ModulePath -Force
}

Describe 'TINA scaffold' {
    It 'imports without error' {
        { Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force -ErrorAction Stop } |
            Should -Not -Throw
    }

    It 'exposes Get-TINAInfo with a complete result object' {
        $info = Get-TINAInfo
        $info.Version           | Should -Match '^\d+\.\d+\.\d+$'
        $info.ModuleRoot        | Should -Exist
        $info.LogRoot           | Should -Exist
        $info.ExportedFunctions | Should -Contain 'Get-TINAInfo'
    }

    It 'recreates logs/ and skills-source/ if deleted' {
        # Exercised on a TestDrive COPY of the module: skills-source/ holds
        # real provenance records now, and deleting the live one would
        # destroy them (it also churned .gitkeep on every run).
        $sandbox = Join-Path $TestDrive 'TINA-selfheal'
        New-Item -ItemType Directory -Path $sandbox -Force | Out-Null
        Copy-Item (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Destination $sandbox
        Import-Module (Join-Path $sandbox 'TINA.psm1') -Force
        $skills = Join-Path $sandbox 'skills-source'
        $skills | Should -Exist
        Remove-Item -LiteralPath $skills -Recurse -Force
        Import-Module (Join-Path $sandbox 'TINA.psm1') -Force
        $skills | Should -Exist
        # Restore the real module for the remaining tests
        Import-Module (Join-Path $PSScriptRoot '..' 'TINA' 'TINA.psm1') -Force
    }

    It 'has comment-based help on every exported function' {
        foreach ($fn in (Get-TINAInfo).ExportedFunctions) {
            $help = Get-Help $fn -ErrorAction Stop
            $help.Synopsis        | Should -Not -BeNullOrEmpty
            @($help.Examples).Count | Should -BeGreaterThan 0
        }
    }
}
