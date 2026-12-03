# 从这里开始

本指南从当前源码在 Windows 本机建立独立、可停启的实例（迁移至 `001`～`016`）。首次启动使用离线摘要替身，无需模型账号；配置 `DASHSCOPE_API_KEY` 后即可使用 `Qwen3.8-Omni-Flash`（默认）和 `DeepSeek-V4.1-Flash` 生成真实单语纯 Markdown 笔记。

## 1. 环境准备

启动 Docker Desktop 并切换到 Linux 容器。两条路线均使用 Docker Desktop 和浏览器；路线 A 需本机 Node.js 22.12+，路线 B 完全在容器内构建前端。[依赖安装与自检](DEPENDENCIES.md)

```powershell
function Invoke-VsaDocker {
    & docker --context desktop-linux @args
    if ($LASTEXITCODE -ne 0) { throw "Docker failed with exit code $LASTEXITCODE" }
}

Invoke-VsaDocker info --format '{{.OSType}}'
Invoke-VsaDocker compose version
```

## 2. 构建前端与容器镜像

### 路线 A · 用本机 Node 构建前端

```powershell
node --version
Push-Location .\frontend
try {
    npm.cmd ci --registry https://registry.npmjs.org --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' }
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
} finally {
    Pop-Location
}
```

### 路线 B · 在 Docker 内构建前端

在尚未生成 `frontend/dist` 的新目录执行，静态产物会写入 `frontend/dist/`：

```powershell
$VsaFrontend = (Resolve-Path .\frontend).Path
$VsaDist = Join-Path $VsaFrontend 'dist'
if (Test-Path -LiteralPath $VsaDist) { throw 'Use a fresh source directory without frontend/dist' }
New-Item -ItemType Directory -Path $VsaDist -ErrorAction Stop | Out-Null
$VsaFrontendMounts = @(
    '--mount', "type=bind,source=$VsaFrontend,target=/input,readonly",
    '--mount', "type=bind,source=$VsaDist,target=/output"
)
$VsaBuildFrontend = 'mkdir /work; cd /work; cp /input/index.html /input/package.json /input/package-lock.json /input/tsconfig.json /input/vite.config.ts .; cp -R /input/src .; npm ci --registry https://registry.npmjs.org --no-audit --no-fund; npm run build; cp -R dist/. /output/'
Invoke-VsaDocker run --rm @VsaFrontendMounts node:22-bookworm-slim sh -ec $VsaBuildFrontend
```

### 构建应用镜像

从源码根目录执行（API 与 Worker 复用包含 `001`～`016` 迁移、FFmpeg 与千问平台临时 OSS 音轨上传组件的运行镜像）：

```powershell
if (-not (Test-Path -LiteralPath .\frontend\dist\index.html)) { throw 'Frontend build output missing' }
$VsaApiImage = 'vsa-local-api:local'
$VsaWorkerImage = 'vsa-local-worker:local'
$VsaWebImage = 'vsa-local-web:local'

Invoke-VsaDocker build --target runtime -t $VsaApiImage .\backend
Invoke-VsaDocker build -f .\deploy\Dockerfile.source-worker --build-arg "VSA_API_BASE=$VsaApiImage" -t $VsaWorkerImage .\deploy
Invoke-VsaDocker build -f .\deploy\Dockerfile.web -t $VsaWebImage .
Invoke-VsaDocker pull postgres:17-alpine
Invoke-VsaDocker pull rustfs/rustfs:1.0.4
```

## 3. 创建并初始化独立实例

以下脚本将私密参数写入当前 Windows 用户目录下的 `compose.env`（仓库外），Web 仅绑定回环端口。若同名项目或端口已被占用，请先修改 `$VsaProject` 与 `$VsaPort`。

```powershell
$VsaProject = 'vsa-first'
$VsaPort = 58116
$VsaLabel = "label=com.docker.compose.project=$VsaProject"
if ((Invoke-VsaDocker ps -aq --filter $VsaLabel) -or
    (Invoke-VsaDocker network ls -q --filter $VsaLabel) -or
    (Invoke-VsaDocker volume ls -q --filter $VsaLabel)) {
    throw 'Project name is already in use'
}
if (Get-NetTCPConnection -State Listen -LocalPort $VsaPort -ErrorAction SilentlyContinue) {
    throw 'The loopback port is already in use'
}
$Conflicting = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(WP07_|VSA_S312_|SUPPORT_EMAIL$|BILIBILI_IMPORT_ENABLED$|COMPOSE_)' })
if ($Conflicting.Count) { throw 'Use a fresh PowerShell session without deploy variables' }
$env:COMPOSE_DISABLE_ENV_FILE = '1'

function New-VsaSecret {
    $Bytes = [byte[]]::new(16)
    $Rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $Rng.GetBytes($Bytes)
        return -join ($Bytes | ForEach-Object { $_.ToString('x2') })
    } finally { $Rng.Dispose() }
}

$VsaPrivate = Join-Path $env:LOCALAPPDATA "VideoSummaryApp\$VsaProject"
$VsaEnvFile = Join-Path $VsaPrivate 'compose.env'
if (Test-Path -LiteralPath $VsaEnvFile) { throw 'A private settings file already exists' }
New-Item -ItemType Directory -Path $VsaPrivate -Force -ErrorAction Stop | Out-Null
@(
    "WP07_PROJECT_NAME=$VsaProject"
    "WP07_HTTP_PORT=$VsaPort"
    'WP07_DB=video_summary'
    "WP07_INIT_PASSWORD=$(New-VsaSecret)"
    "WP07_MAINT_PASSWORD=$(New-VsaSecret)"
    "WP07_RUNTIME_PASSWORD=$(New-VsaSecret)"
    "WP07_OBJECT_ACCESS_KEY=$((New-VsaSecret).Substring(0,20))"
    "WP07_OBJECT_SECRET_KEY=$(New-VsaSecret)"
    "WP07_APP_IMAGE=$VsaApiImage"
    "VSA_S312_WORKER_IMAGE=$VsaWorkerImage"
    "WP07_WEB_IMAGE=$VsaWebImage"
    'VSA_S312_MODE=offline'
    'VSA_S312_MODEL_CALLS=false'
    'VSA_S312_DEEPSEEK_ENABLED=false'
    'VSA_S312_SUPPORT_EMAIL='
    'BILIBILI_IMPORT_ENABLED=false'
) | Set-Content -LiteralPath $VsaEnvFile -Encoding ASCII -ErrorAction Stop

$VsaCompose = @('compose', '--project-name', $VsaProject, '--env-file', $VsaEnvFile,
    '-f', '.\deploy\compose.wp07.yaml', '-f', '.\deploy\compose.s3-12.yaml')
$VsaUrl = "http://127.0.0.1:$VsaPort"
Invoke-VsaDocker @VsaCompose config --quiet
```

### 初始化数据库与开放门禁

```powershell
Invoke-VsaDocker @VsaCompose up -d --wait --pull never --no-build db object-store
Invoke-VsaDocker @VsaCompose --profile initialize run --rm --no-deps --pull never volume-init
Invoke-VsaDocker @VsaCompose --profile initialize run --rm --no-deps --pull never initialize
Invoke-VsaDocker @VsaCompose up -d --no-deps --pull never --no-build api worker web

Invoke-VsaDocker @VsaCompose ps
curl.exe -sS -o NUL -w "%{http_code}$([char]10)" "$VsaUrl/api/health/live"
curl.exe -sS -o NUL -w "%{http_code}$([char]10)" "$VsaUrl/api/health/ready"
```

初始化将列出 `001`～`016` 并显示门禁为 `CLOSED`（此时 `live=200`、`ready=503`）。核对无误后执行开门：

```powershell
Invoke-VsaDocker @VsaCompose --profile maintenance run --rm --no-deps --pull never maintenance python -m app.maintenance open
curl.exe -fsS "$VsaUrl/api/health/ready"
```

## 4. 注册、导入与可选真实模型

1. 打开 `http://127.0.0.1:58116/` 注册并登录。
2. 选择「本地文件」，设置输出语言、笔记风格与可选补充要求，确认授权后上传短小的 H.264 MP4（可用下方命令生成 3 秒合成测试片）。
3. 等待任务进入「已完成」后，在纯阅读结果页查看 Markdown 笔记、展开底部折叠字幕，并可「复制全文」或「导出 .md」。

```powershell
$VsaSample = Join-Path $VsaPrivate 'samples'
New-Item -ItemType Directory -Force -Path $VsaSample | Out-Null
$VsaSampleArgs = @(
    '--mount', "type=bind,source=$VsaSample,target=/out", $VsaApiImage,
    '-n', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=15:d=3',
    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3',
    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', '/out/sample.mp4'
)
Invoke-VsaDocker run --rm --network none --user 0:0 --entrypoint ffmpeg @VsaSampleArgs
```

### 启用真实模型与可选 Bilibili 导入

等待活动任务结束后，编辑 `$VsaEnvFile` 并填入按量 `DASHSCOPE_API_KEY`（真实调用将按量计费；`DEEPSEEK_SUMMARY_TIMEOUT_SECONDS` 默认 `3600` 秒）：

```dotenv
VSA_S312_MODE=qwen
VSA_S312_MODEL_CALLS=true
VSA_S312_KEY=replace_with_your_authorized_key
VSA_S312_DEEPSEEK_ENABLED=true
VSA_S312_DEEPSEEK_SUMMARY_TIMEOUT=3600
```

随后刷新配置并重启 `api` 与 `worker`（如需开启 Bilibili 导入，须叠加 `deploy/compose.stage-c.yaml` 并先构建/提供 `VSA_BILIBILI_IMAGE`，详见[本机部署与运维](../deploy/README.md)）：

```powershell
Invoke-VsaDocker @VsaCompose config --quiet
Invoke-VsaDocker @VsaCompose up -d --no-deps --pull never --no-build api worker
curl.exe -fsS "$VsaUrl/api/health/ready"
```

## 5. 停止、重启与排障

```powershell
$VsaProject = 'vsa-first'
$VsaPort = 58116
$VsaEnvFile = Join-Path $env:LOCALAPPDATA "VideoSummaryApp\$VsaProject\compose.env"
$env:COMPOSE_DISABLE_ENV_FILE = '1'
$VsaCompose = @('compose', '--project-name', $VsaProject, '--env-file', $VsaEnvFile,
    '-f', '.\deploy\compose.wp07.yaml', '-f', '.\deploy\compose.s3-12.yaml')
$VsaUrl = "http://127.0.0.1:$VsaPort"

# 安全停机
Invoke-VsaDocker @VsaCompose --profile maintenance run --rm --no-deps --pull never maintenance python -m app.maintenance close
Invoke-VsaDocker @VsaCompose stop

# 重新启动
Invoke-VsaDocker @VsaCompose up -d --wait --pull never --no-build db object-store
Invoke-VsaDocker @VsaCompose up -d --no-deps --pull never --no-build api worker web
Invoke-VsaDocker @VsaCompose --profile maintenance run --rm --no-deps --pull never maintenance python -m app.maintenance open
curl.exe -fsS "$VsaUrl/api/health/ready"
```

| 现象 | 排查要点 |
| --- | --- |
| `live=200` 但 `ready=503` | 使用 `maintenance` 服务执行 `python -m app.maintenance status`，核对初始化正常后执行 `open`。 |
| 任务持续排队 | 检查 `ready` 与 `worker` 日志；离线模式确认 `VSA_S312_MODE=offline`、`VSA_S312_MODEL_CALLS=false`。 |
| 媒体校验失败 | 确认使用受支持的 MP4/MOV（H.264 视频，AAC/MP3 或无音轨）。 |

日志查看：`Invoke-VsaDocker @VsaCompose logs --tail 80 web api worker`（详细运维见[本机部署与运维](../deploy/README.md)）。
