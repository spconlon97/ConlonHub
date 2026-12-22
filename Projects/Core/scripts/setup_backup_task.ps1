param(
    [string]$At = "03:00",
    [switch]$Remove
)

# Register (or remove) the daily "ConlonHub Backup" scheduled task.
# It runs as the current user, only when signed in, without a window, and
# catches up after a missed run. Results go to
# %LOCALAPPDATA%\ConlonHub\backups\last_backup.json.

$ErrorActionPreference = "Stop"
$taskName = "ConlonHub Backup"

if ($Remove) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Host "Removed scheduled task '$taskName'."
    } else {
        Write-Host "Scheduled task '$taskName' is not registered."
    }
    exit 0
}

$coreDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$pythonw = Join-Path $coreDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path -LiteralPath $pythonw)) {
    throw "pythonw.exe not found in .venv. Create .venv from the Setup instructions."
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m app.core.backup" -WorkingDirectory $coreDir
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description "Daily backup of Conlon Hub databases (local only)." -Force | Out-Null
Write-Host "Registered '$taskName' daily at $At." -ForegroundColor Green
Write-Host "Run it now with: Start-ScheduledTask -TaskName '$taskName'"
