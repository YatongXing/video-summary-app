# 依赖安装与自检

以下步骤适用于 **Windows / macOS / Linux**。一键部署只需安装 Docker 与浏览器；只有修改前端源码或运行开发者隔离验收脚本时，才需要额外的本机工具。

| 工具 | Docker 一键部署 | 本地开发（前端热重载） | 用途 |
| --- | --- | --- | --- |
| Docker & Compose v2 | 必需 | 必需 | 自动构建镜像并运行 6 个服务：Web（Nginx）、API、Worker、PO Token Sidecar（`pot-provider`）、PostgreSQL 17 与 RustFS。 |
| 现代浏览器（Chrome / Edge / Safari / Firefox） | 必需 | 必需 | 访问应用页面。 |
| Node.js 22.12+（含 npm） | 不需要（容器内自动编译） | 必需 | 运行 `npm run dev` 热重载及 `npm run build` / `npm run test:ui`（Windows PowerShell 请使用 `npm.cmd`）。 |
| Git | 克隆仓库时需要 | 克隆仓库时需要 | 下载源码压缩包解压时可省略。 |

---

## 1. 安装并检查 Docker 与 Compose v2

### Windows（PowerShell）

1. 安装 [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)，安装时选择 **WSL 2** 后端，并确保使用 **Linux containers**。
2. 如系统尚未启用 WSL 2，可在管理员 PowerShell 执行 `wsl --install`（或 `wsl --update`）并按提示重启。
3. 打开普通 PowerShell 校验引擎与 Compose（如存在多上下文，显式确认 `desktop-linux`）：

```powershell
wsl --status
docker --context desktop-linux info --format '{{.OSType}}'
docker --context desktop-linux compose version
```

### macOS

1. 安装并启动 [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/)。
2. 在终端执行校验：

```bash
docker info --format '{{.OSType}}'
docker compose version
```

### Linux

1. 按发行版安装 [Docker Engine](https://docs.docker.com/engine/install/) 与 `docker-compose-plugin`。
2. 确认当前用户有权限访问 Docker 守护进程（或已加入 `docker` 用户组）：

```bash
docker info --format '{{.OSType}}'
docker compose version
```

> 首次构建镜像需要联网拉取基础镜像与依赖；若所在网络要求代理，请在 Docker Desktop 设置或 Docker daemon 中配置 HTTP/HTTPS 代理。

---

## 2. 按需安装本地开发工具

### Node.js 22.12+（仅本地前端热重载 / UI 测试需要）

从 [Node.js 官网](https://nodejs.org/en/download) 安装 22.x（≥ 22.12.0）：

```bash
node --version
npm --version
```

> Windows PowerShell 若阻止运行 `npm.ps1`，可直接使用 `npm.cmd`。

### 后端单元测试（Docker 内运行）

无需在宿主机安装 Python 或 `pip` 依赖，直接通过 `backend/Dockerfile` 的 `test` 目标运行 pytest：

```bash
docker build -f backend/Dockerfile --target test -t vsa-backend-test ./backend
docker run --rm vsa-backend-test python -m pytest -v -o cache_dir=/tmp/pytest_cache
```

---

## 3. 容器内自动提供的组件与模型账户

| 依赖 | 提供方式 |
| --- | --- |
| **PostgreSQL 17、RustFS 1.0.4** | 由根目录 `docker-compose.yml` 自动拉起，`api` / `worker` 启动时自动执行基线迁移与存储桶初始化，宿主机无需单独安装。 |
| **Python 运行库、FFmpeg / FFprobe、Deno、yt-dlp[default]** | 由后端镜像统一内置安装（含 `yt-dlp-ejs` 与 `bgutil-ytdlp-pot-provider` 插件，支持 Bilibili / YouTube 抓取与多格式转码），宿主机无需预装 FFmpeg 或 Deno。 |
| **PO Token Sidecar（`pot-provider`）** | 由根目录 `docker-compose.yml` 默认拉起（`brainicism/bgutil-ytdlp-pot-provider:latest`），与 `worker` 自动互联用于降低 YouTube BotGuard 风控拦截。 |
| **模型账户（可选）** | `DASHSCOPE_API_KEY` 留空即进入离线演示模式；需要真实生成笔记时，准备千问服务按量 `DASHSCOPE_API_KEY` 并保证容器可访问千问 API（详见 [千问模型与临时音频配置](guides/QWEN_OSS.md)）。 |
| **临时媒体传输** | Qwen 与 DeepSeek 均复用千问平台临时 OSS 上传音轨执行异步 ASR，无需自建阿里云私有 OSS 桶。 |

准备好后，回到 [README](../README.md) 或打开 [从这里开始](GETTING_STARTED.md) 启动服务。
