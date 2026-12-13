# 把合并产物推到线上容器（可回滚）
# 用法：pwsh -File scripts\deploy_ui.ps1 -Dist "runtime\work\ui\dist"
param(
  [string]$Dist = "runtime\runtime\work\ui\dist",
  [string]$Container = "kb-webapp",
  [string]$RemoteStatic = "/app/backend/webapp/static/",
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = "C:\FinalProjectYeb\P5F 企业级知识库项目"
Set-Location $root

$files = @("index.html", "style.css", "app.js", "i18n.js", "docai.css", "docai.js", "theme.js")
foreach ($f in $files) {
  if (-not (Test-Path (Join-Path $Dist $f))) { throw "缺少合并产物: $Dist\$f" }
}

# 1) 先备份线上静态文件（回滚用）：优先从容器里取真实线上版本，取不到再退回仓库副本
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$backup = "runtime\work\ui\live-backup-$ts"
New-Item -ItemType Directory -Force -Path $backup | Out-Null
docker cp "${Container}:${RemoteStatic}." $backup 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Output "[deploy] ⚠ 容器内取备份失败，退回仓库 backend\webapp\static 副本"
  foreach ($f in $files) { Copy-Item (Join-Path "backend\webapp\static" $f) (Join-Path $backup $f) -Force }
}
Write-Output "[deploy] 线上静态已备份 -> $backup"

if ($DryRun) { Write-Output "[deploy] DryRun：不写文件、不重启容器"; return }

# 2) 落地到仓库 backend/webapp/static（保持 LF，和 git 约定一致）
foreach ($f in $files) { Copy-Item (Join-Path $Dist $f) (Join-Path "backend\webapp\static" $f) -Force }
Write-Output "[deploy] 已写入 backend\webapp\static"

# 3) 进容器（静态文件是 bake 进镜像的，不走 volume）
docker cp "backend\webapp\static\." "${Container}:${RemoteStatic}"
if ($LASTEXITCODE -ne 0) { throw "docker cp 失败" }
Write-Output "[deploy] 已 docker cp 到 ${Container}:${RemoteStatic}"

# 4) 重启并等健康
docker restart $Container | Out-Null
for ($i = 0; $i -lt 40; $i++) {
  Start-Sleep -Seconds 2
  $st = (docker inspect -f "{{.State.Health.Status}}" $Container) 2>$null
  if ($st -eq "healthy") { Write-Output "[deploy] $Container healthy（$((($i+1)*2))s）"; break }
  if ($i -eq 39) { Write-Output "[deploy] ⚠ 健康检查未在 80s 内变 healthy，当前: $st" }
}

# 5) 冒烟
try {
  $code = (Invoke-WebRequest "http://127.0.0.1:12305/" -UseBasicParsing -TimeoutSec 10).StatusCode
  Write-Output "[deploy] GET / -> $code"
} catch { Write-Output "[deploy] ⚠ 冒烟失败: $($_.Exception.Message)" }
