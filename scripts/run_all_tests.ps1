# 全量测试入口（Windows / PowerShell）
#
#   pwsh -File scripts/run_all_tests.ps1
#   pwsh -File scripts/run_all_tests.ps1 -Filter webapp
#
# 依赖：本机 PostgreSQL（业务库 kb）与 .venv。测试每个进程用独立 schema，跑完自动 DROP。

param(
    [string]$Filter = "",
    [string]$Python = ".venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

if (-not $env:WEBAPP_DATABASE_URL) {
    $envFile = Join-Path $root ".env"
    if (Test-Path -LiteralPath $envFile) {
        $line = Get-Content -LiteralPath $envFile |
            Where-Object { $_ -match '^\s*WEBAPP_DATABASE_URL\s*=' } |
            Select-Object -First 1
        if ($line) {
            $env:WEBAPP_DATABASE_URL = ($line -split '=', 2)[1].Trim()
        }
    }
}

$env:PYTHONPATH = "$root\backend;$root\agent\graphs;$root\agent\retriever;$root\agent\harness;$root\evals;$root\delivery"
$env:LANGFUSE_TRACING = "0"
$env:PARSING_OFFLINE = "1"

if (-not $env:WEBAPP_DATABASE_URL) {
    Write-Error "WEBAPP_DATABASE_URL 未设置：请在 .env 或用环境变量指定 kb_app 的 DSN"
}

if ($Filter) {
    & $Python -m pytest -k $Filter
} else {
    & $Python -m pytest
}
exit $LASTEXITCODE
