# 从这里开始

本指南说明根目录 `docker-compose.yml` 一键部署背后的初始化机制、首启验证、离线/真实模型切换、日常停启与排障方法。快速命令见 [README](../README.md)。

---

## 1. 一键启动内部发生了什么

执行 `docker compose up -d --build` 后，Compose 会按依赖顺序拉起 **6 个无共享卷服务**（`db`、`object-store`、`api`、`pot-provider`、`worker`、`web`）：

1. **多阶段构建**：`web` 通过 [Dockerfile.web](../deploy/Dockerfile.web) 在容器内用 Node 22 编译前端静态产物，再交给 UID `10001` 的非特权 Nginx 反向代理（配置模板见 [nginx.conf.template](../deploy/nginx.conf.template) 与 [nginx-unpriv.conf](../deploy/nginx-unpriv.conf)）；`api` 与 `worker` 共用后端镜像（[Dockerfile](../backend/Dockerfile)），内置 `ffmpeg`、**Deno** 运行时、`yt-dlp[default]` 与 `bgutil-ytdlp-pot-provider` 插件（Bilibili 与 YouTube 提取均在 `worker` 内通过白名单校验直接执行）。默认常驻 `pot-provider`（`brainicism/bgutil-ytdlp-pot-provider:latest`）自动为 `worker` 签发 YouTube PO Token；如需代理或登录态，可在 `.env` 配置 `YOUTUBE_PROXY`（Docker 内连接宿主机代理请用 `host.docker.internal`）、`YOUTUBE_COOKIES_FILE`（支持 `:ro` 只读挂载，Worker 按任务拷贝使用）或自定义 `YOUTUBE_POT_SERVER_URL`。
2. **基础设施就绪**：拉起 `db`（PostgreSQL 17，单库用户 `vsa`）与 `object-store`（RustFS 1.0.4，通用 S3 兼容接口）并等待健康检查通过。
3. **启动时幂等初始化**：`api` 与 `worker` 启动时自动执行基线迁移（`migrations.ensure_migrated()`）并自动创建/校验 S3 存储桶（`storage.ensure_bucket()`），无需独立的 `bootstrap` 容器。
4. **启动业务服务**：`api`、`worker`（默认 `WORKER_CONCURRENCY=2` 并发任务槽位）与 `web` 就绪，仅绑定 `127.0.0.1:${APP_PORT:-8080}`（默认 `http://localhost:8080`）。

> 若你在 Windows 同时维护了 `vsa-local` 或多 Docker 上下文，请在下列命令的 `docker` 后加上 `--context desktop-linux`。

---

## 2. 首次启动验证（离线演示模式）

1. 确认 `.env` 已从 `.env.example` 复制（默认 `DASHSCOPE_API_KEY` 留空，自动运行离线演示模式，不产生模型费用）。
2. 启动后执行健康检查（应返回 `{"status":"ready"}`）：

```bash
curl -fsS http://127.0.0.1:8080/api/health/ready
```

3. 打开浏览器访问 `http://localhost:8080/`，注册并登录。
4. 可用容器内置 `ffmpeg` 在临时目录生成 3 秒合成测试视频验证上传、离线摘要与导出：

```bash
# macOS / Linux
docker compose exec -T worker ffmpeg -n -v error \
  -f lavfi -i color=c=blue:s=320x180:r=15:d=3 \
  -f lavfi -i sine=frequency=440:duration=3 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest -f mp4 -movflags frag_keyframe+empty_moov - > sample.mp4
```

```powershell
# Windows PowerShell（使用容器生成到当前目录）
docker run --rm --mount "type=bind,source=${PWD},target=/out" --entrypoint ffmpeg video-summary-app-backend:local `
  -n -v error -f lavfi -i color=c=blue:s=320x180:r=15:d=3 -f lavfi -i sine=frequency=440:duration=3 `
  -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest /out/sample.mp4
```

5. 上传 `sample.mp4`（或提交合法 HTTPS Bilibili BV 播放页 / YouTube 单视频链接），等待任务变为 `Completed`，即可查看 Markdown 笔记、展开底部折叠字幕、复制全文或导出 `.md`。

---

## 3. 启用真实模型（内置 DashScope 或前端自定义供应商）

除了通过 `.env` 配置内置千问供应商外，`v2.0.0` 起支持在左侧主导航的 **模型管理** 页面直接新增、编辑、测试连通和启停视频处理模型与 ASR 语音转写模型供应商（个人自定义供应商彼此隔离，API Key 后端加密入库）。

### 方式 A：通过 `.env` 自动启用内置千问供应商

编辑根目录 `.env` 并填入按量计费的 `DASHSCOPE_API_KEY`（详见 [千问模型与临时音频配置](guides/QWEN_OSS.md)）：

```dotenv
DASHSCOPE_API_KEY=sk-your-key
DEEPSEEK_ENABLED=auto
# 生产环境（AUTH_COOKIE_SECURE=true）保存自定义 API Key 时必填：
# MODEL_SECRET_ENCRYPTION_KEY=<python -c "import secrets; print(secrets.token_urlsafe(32))">
# 如需在自定义供应商中接入本机 Ollama / 局域网模型，可开启（默认关闭防 SSRF）：
# ALLOW_PRIVATE_MODEL_URLS=false
```

然后重建受影响容器使其生效（`DASHSCOPE_API_KEY` 同时传入 `api` 用于管理员内置连通性测试与 `worker` 用于任务执行）：

```bash
docker compose up -d
curl -fsS http://127.0.0.1:8080/api/config/public
```

返回的数据将包含 `available_models`（如 `["qwen3.8-omni-flash", "qwen3.8-flash", "deepseek-v4.1-flash-1214"]`）、`available_asr_models`、`supported_extensions` 与 `enabled_platforms`。若想仅开放默认模型，请将 `DEEPSEEK_ENABLED=false` 与 `QWEN_FLASH_ENABLED=false`。

### 方式 B：在前端「模型管理」页面配置自定义供应商

登录应用后进入左侧 **模型管理** 页面，点击「新增模型供应商」，选择 **视频处理模型** 或 **ASR 语音转写模型**，填写 API 地址与 API Key 并点击「测试连通性」；通过后系统将默认选中首个可用模型并自动启用（也可手动添加带 `/` 的模型 ID 如 `Qwen/Qwen2.5-VL-72B-Instruct`）。

---

## 4. 本地开发模式（前后端双热重载）

本地修改代码时，叠加 [docker-compose.dev.yml](../docker-compose.dev.yml)：

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
cd frontend
npm install
npm run dev
```

- 前端热重载地址：`http://localhost:5173`（通过 Vite 代理将 `/api/*` 转发至 `127.0.0.1:${DEV_API_PORT:-8000}`）。
- 后端 `api` 挂载了 `./backend/app` 并启用 `uvicorn --reload`，修改 Python 代码后自动重载；修改 `worker` 逻辑后可执行 `docker compose -f docker-compose.yml -f docker-compose.dev.yml restart worker`。

---

## 5. 停止、升级与排障

```bash
# 停止服务（保留数据库与对象存储卷）
docker compose stop

# 重新启动
docker compose up -d

# 查看运行状态与日志
docker compose ps
docker compose logs --tail 80 api worker pot-provider web
```

如需接入云端 PostgreSQL 或托管 S3 兼容对象存储，只需在 `.env` 配置通用 `S3_ENDPOINT_URL`、`S3_BUCKET`、`S3_ACCESS_KEY`、`S3_SECRET_KEY`、`S3_REGION`、`S3_ADDRESSING_STYLE` 及数据库凭据（`VSA_DB_*`）。

| 现象 | 排查要点 |
| --- | --- |
| `api` 或 `worker` 健康检查失败 | 查看 `docker compose logs --tail 80 api worker`，确认 PostgreSQL 与 S3 对象存储均已健康且凭据一致。 |
| 从 `v1.8.x` 旧版升级 | `v1.9.0` 已将历史迁移整合为单用户基线 `001_initial_schema.sql`，**不兼容旧三角色数据库卷**；请使用新 Compose 项目名或执行 `docker compose down -v` 全新初始化。 |
| 端口 `8080` 被占用 | 在 `.env` 修改 `APP_PORT=18081` 等空闲端口后重新执行 `docker compose up -d`。 |
| 媒体校验失败 | 确认本地视频为 `.mp4`/`.mov`/`.mkv`/`.webm`/`.avi`/`.flv`/`.ts`/`.m4v`（H.264/HEVC/VP9/AV1 视频，AAC/MP3/Opus/FLAC 或无音轨），时长 ≤ 2 小时、大小 ≤ 2 GB。 |
| YouTube 导入提示受限 / 不可用 | 确认 `.env` 中 `YOUTUBE_PROXY` 是否正确（Docker 内连接宿主机代理应使用 `host.docker.internal` 而非 `127.0.0.1`），检查 `pot-provider` 日志并按需挂载只读 `YOUTUBE_COOKIES_FILE`。 |
| 完全重置本机测试实例 | **注意会清空全部数据**：执行 `docker compose down -v`。 |
