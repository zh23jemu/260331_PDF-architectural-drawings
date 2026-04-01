param(
    [Parameter(Mandatory = $false)]
    [string]$InputDir = ".",

    [Parameter(Mandatory = $false)]
    [string]$PythonExe = ".\.venv\Scripts\python.exe",

    [Parameter(Mandatory = $false)]
    [switch]$Recurse
)

$ErrorActionPreference = "Stop"

$resolvedInputDir = (Resolve-Path $InputDir).Path
$resolvedPythonExe = (Resolve-Path $PythonExe).Path
$scriptPath = Join-Path $PSScriptRoot "wall_detector.py"

if (-not (Test-Path $scriptPath)) {
    throw "Cannot find wall_detector.py at $scriptPath"
}

$files = if ($Recurse) {
    Get-ChildItem -Path $resolvedInputDir -Filter *.pdf -File -Recurse
} else {
    Get-ChildItem -Path $resolvedInputDir -Filter *.pdf -File
}

$files = $files | Where-Object {
    $_.BaseName -notlike "*_annotated" -and
    $_.BaseName -notlike "*_baseline"
}

if (-not $files) {
    Write-Host "No source PDFs found in $resolvedInputDir"
    exit 0
}

foreach ($file in $files) {
    $base = [System.IO.Path]::GetFileNameWithoutExtension($file.Name)
    $outputPdf = Join-Path $file.DirectoryName "${base}_annotated.pdf"
    $outputJson = Join-Path $file.DirectoryName "${base}_walls.json"

    Write-Host "Processing $($file.FullName)"

    & $resolvedPythonExe $scriptPath `
        --input $file.FullName `
        --output-pdf $outputPdf `
        --output-json $outputJson
}
