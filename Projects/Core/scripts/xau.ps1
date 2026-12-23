param(
    [string]$Import,
    [ValidateSet("M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1")]
    [string]$Timeframe = "D1",
    [switch]$Signal,
    [switch]$Backtest,
    [switch]$Series
)

# XAU/USD paper strategy. Prices come only from CSV files you export yourself.
#   -Import "file.csv" [-Timeframe D1]   add/replace bars (TradingView, MT5 or Date/Open/High/Low/Close CSV)
#   -Signal                              latest strategy signal
#   -Backtest                            backtest summary
#   -Series                              which price series are stored (default)

$ErrorActionPreference = "Stop"

$pythonCandidates = @(
    (Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"),
    (Join-Path $PSScriptRoot "..\.venv-windows\Scripts\python.exe")
)
$pythonPath = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonPath) {
    throw "MARVIS Python environment not found. Create .venv from the Setup instructions."
}

$arguments = @("-m", "app.modules.tradingbot.strategy.cli", "--timeframe", $Timeframe)
if ($Import) {
    $full = (Resolve-Path -LiteralPath $Import).Path
    $arguments += @("--import", $full)
} elseif ($Signal) {
    $arguments += "--signal"
} elseif ($Backtest) {
    $arguments += "--backtest"
} else {
    $arguments += "--series"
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
} elseif ($Import) {
    Write-Host "Imported $($result.imported) bars; $($result.symbol) $($result.timeframe) now has $($result.total)." -ForegroundColor Green
} elseif ($Signal) {
    Write-Host "Signal: $($result.signal)  close $($result.close)  at $($result.time)"
    if ($result.stop) { Write-Host "Stop $($result.stop)  target $($result.target)" }
} elseif ($Backtest) {
    Write-Host "Trades $($result.trades), win rate $($result.win_rate_pct)%, return $($result.total_return_pct)%, max drawdown $($result.max_drawdown_pct)%"
} elseif (-not $result.series) {
    Write-Host "No prices imported yet."
} else {
    $result.series | Format-Table symbol, timeframe, bars, first, last -AutoSize
}

exit $exitCode
