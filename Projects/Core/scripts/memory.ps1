param(
    [switch]$Add,
    [ValidateSet("decision", "fact", "preference", "note")]
    [string]$Kind = "note",
    [string]$Title,
    [string]$Body = "",
    [string]$Tags = "",
    [string]$Search,
    [string]$Archive,
    [int]$Limit = 20
)

# Manage Conlon Hub long-term memory (notes MARVIS can read).
# Default: list recent notes.
#   -Add -Kind decision -Title "..." -Body "..." [-Tags "a,b"]
#   -Search "text"
#   -Archive <note-id>   (hides a note; notes are never deleted)

$ErrorActionPreference = "Stop"

$pythonCandidates = @(
    (Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"),
    (Join-Path $PSScriptRoot "..\.venv-windows\Scripts\python.exe")
)
$pythonPath = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonPath) {
    throw "MARVIS Python environment not found. Create .venv from the Setup instructions."
}

$arguments = @("-m", "app.core.memory.cli")
if ($Add) {
    if (-not $Title) { throw "-Add needs -Title." }
    $arguments += @("--add", "--kind", $Kind, "--title", $Title, "--body", $Body, "--tags", $Tags)
} elseif ($Search) {
    $arguments += @("--search", $Search, "--limit", $Limit)
} elseif ($Archive) {
    $arguments += @("--archive", $Archive)
} else {
    $arguments += @("--list", "--limit", $Limit)
}

Push-Location (Join-Path $PSScriptRoot "..")
try {
    $output = & $pythonPath @arguments
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

$result = $output | ConvertFrom-Json
if (-not $result.ok) {
    Write-Host "Failed: $($result.error)" -ForegroundColor Red
} elseif ($Add) {
    Write-Host "Saved $($result.note.kind): $($result.note.title)" -ForegroundColor Green
} elseif ($Archive) {
    if ($result.archived) { Write-Host "Archived." -ForegroundColor Green } else { Write-Host "No active note with that ID." -ForegroundColor Yellow }
} elseif (-not $result.notes) {
    Write-Host "No notes found."
} else {
    $result.notes | Format-Table kind, title, created_at, note_id -AutoSize
}

exit $exitCode
