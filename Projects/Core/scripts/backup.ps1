param(
    [switch]$Verify,
    [string]$Restore,
    [string]$CopyTo,
    [string]$Path
)

# Back up the Conlon Hub databases, or verify, copy or restore a backup.
# Default: make a backup now in %LOCALAPPDATA%\ConlonHub\backups.
#   -Verify [-Path <folder>]  restore-test a backup (newest by default) in a temp folder
#   -CopyTo E:\               copy the newest verified backup to a drive
#   -Restore <folder>         replace the databases (MARVIS must be stopped)

$ErrorActionPreference = "Stop"

$pythonCandidates = @(
    (Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"),
    (Join-Path $PSScriptRoot "..\.venv-windows\Scripts\python.exe")
)
$pythonPath = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonPath) {
    throw "MARVIS Python environment not found. Create .venv from the Setup instructions."
}

$chosen = @($Verify.IsPresent, [bool]$Restore, [bool]$CopyTo) | Where-Object { $_ }
if ($chosen.Count -gt 1) {
    throw "Use only one of -Verify, -Restore or -CopyTo."
}

$arguments = @("-m", "app.core.backup")
if ($Verify) {
    $arguments += "--verify"
    if ($Path) { $arguments += $Path }
} elseif ($CopyTo) {
    $arguments += @("--copy-to", $CopyTo)
} elseif ($Restore) {
    $task = Get-ScheduledTask -TaskName "ConlonHub MARVIS" -ErrorAction SilentlyContinue
    if ($task -and $task.State -eq "Running") {
        throw "Stop MARVIS first: Stop-ScheduledTask -TaskName 'ConlonHub MARVIS'"
    }
    Write-Host "This replaces the databases in Databases\ with the backup:" -ForegroundColor Yellow
    Write-Host "  $Restore"
    Write-Host "A safety copy of the current databases is saved first."
    $answer = Read-Host "Type RESTORE to continue"
    if ($answer -cne "RESTORE") {
        Write-Host "Restore cancelled. Nothing was changed."
        exit 1
    }
    $arguments += @("--restore", $Restore, "--confirm", "RESTORE")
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
} elseif ($Verify) {
    Write-Host "Verified $($result.databases) databases in $($result.verified)" -ForegroundColor Green
} elseif ($CopyTo) {
    Write-Host "Copied and verified: $($result.copied)" -ForegroundColor Green
} elseif ($Restore) {
    Write-Host "Restored: $($result.restored -join ', ')" -ForegroundColor Green
    Write-Host "Safety copy of the previous databases: $($result.safety_backup)"
    Write-Host "Start MARVIS again: Start-ScheduledTask -TaskName 'ConlonHub MARVIS'"
} else {
    Write-Host "Backed up $($result.databases) databases to $($result.backup)" -ForegroundColor Green
}

exit $exitCode
