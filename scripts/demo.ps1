# Run the README quickstart end to end on examples/demo-project.
# Uses a throwaway copy of the project and a throwaway ledger; never your real one.
#   pwsh scripts/demo.ps1                       # rso-context on PATH
#   pwsh scripts/demo.ps1 -Rso C:\path\to\rso-context.cmd
param(
    [string]$Rso = 'rso-context',
    [string]$Agent = 'demo-agent'
)
$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$work = Join-Path ([System.IO.Path]::GetTempPath()) ('rso-demo-' + [guid]::NewGuid().ToString('N'))
$project = Join-Path $work 'demo-project'
New-Item -ItemType Directory -Path $work | Out-Null
Copy-Item -Recurse (Join-Path $repo 'examples/demo-project') $project
$env:RSO_CONTEXT_HOME = Join-Path $work 'ledger'
$question = 'What frame rate is the final delivery?'

function Invoke-Step {
    Write-Host "`n> rso-context $($args -join ' ')"
    & $Rso @args
    if ($LASTEXITCODE -ne 0) { throw "rso-context exited with $LASTEXITCODE" }
}

Invoke-Step register --agent $Agent --path $project
Invoke-Step ingest --agent $Agent --path $project
Invoke-Step query $question --agent $Agent --path $project
Invoke-Step record-validation --text 'Decision: deliver the final film at 24 fps.' `
    --path $project --agent $Agent --validator producer --result verified `
    --evidence 'Approved in the October 14 review'
Invoke-Step query $question --agent $Agent --path $project

Write-Host "`n# The source changes: the decision becomes 25 fps. Re-ingest and ask again."
$decisions = Join-Path $project 'DECISIONS.md'
$text = [System.IO.File]::ReadAllText($decisions).Replace('at 24 fps', 'at 25 fps')
[System.IO.File]::WriteAllText($decisions, $text)
Invoke-Step ingest --agent $Agent --path $project
Invoke-Step query $question --agent $Agent --path $project

Write-Host "`nDemo copy and ledger: $work (safe to delete)"
