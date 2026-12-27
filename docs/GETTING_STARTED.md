# 从这里开始

本指南说明根目录 `docker-compose.yml` 一键部署背后的初始化机制、管理员初始化、模型供应商配置、本地开发与排障方法。快速命令见 [README](../README.md)。

---

## 1. 一键启动内部发生了什么

执行 `docker compose up -d --build` 后，Compose 会拉起 **6 个无共享卷服务**（`db`、`object-store`、`api`、`pot-provider`、`worker`、`web`）：

1. **轻量多阶段构建**：`web` 通过 [Dockerfile.web](../deploy/Dockerfile.web) 在容器内用 Node 22 编译前端产物，再交给轻量的 `nginxinc/nginx-unprivileged:1.27-alpine` 托管并提供 `/api/*` 流式反代；`api` 与 `worker` 共用后端镜像（[Dockerfile](../backend/Dockerfile)），内置 `ffmpeg`、**Deno**、`yt-dlp[default]` 与 `bgutil-ytdlp-pot-provider`。
2. **基础设施就绪**：拉起 `db`（PostgreSQL 17）与 `object-store`（RustFS 1.0.4）并等待健康检查通过。
3. **自动迁移与建桶**：`api` 与 `worker` 启动时自动执行单基线迁移 `001_initial_schema.sql` 并校验 S3 存储桶。
4. **业务服务就绪**：`api`、`worker` 与 `web` 就绪，默认绑定 `127.0.0.1:${APP_PORT:-8080}`（`http://localhost:8080`）。

---

## 2. 首次启动、提权管理员与配置模型

1. 复制 `.env.example` 为 `.env`，生产环境（`AUTH_COOKIE_SECURE=true`）请务必设置 `MODEL_SECRET_ENCRYPTION_KEY`：

```dotenv
MODEL_SECRET_ENCRYPTION_KEY=<python -c "import secrets; print(secrets.token_urlsafe(32))">
# 如需接入本机 Ollama / vLLM 等内网地址，可开启（默认关闭防 SSRF）：
# ALLOW_PRIVATE_MODEL_URLS=false
```

2. 启动后校验健康状态：

```bash
curl -fsS http://127.0.0.1:8080/api/health/ready
```

3. 打开 `http://localhost:8080/` 注册首个账户（默认角色为普通用户 `USER`）。
4. 使用 CLI 将该账户提升为管理员：

```bash
docker compose exec api python -m app.cli promote-admin your@email.com
```

5. 登录进入左侧 **模型管理** 页面：
   - **管理员**可创建「全局共享」供应商（所有用户可见、可各自启停，密钥仅服务端解密使用）；
   - **所有用户**均可创建「个人私有」供应商（彼此完全隔离，API Key 使用 Fernet 加密入库）。
   - 视频处理模型支持任意 OpenAI 兼容 `/chat/completions` 接口（含带 `/` 的模型 ID 如 `Qwen/Qwen2.5-VL-72B-Instruct`）；
   - ASR 语音转写模型为可选（支持 OpenAI 兼容 `/audio/transcriptions` 与 DashScope FileTrans 协议）。

---

## 3. 本地开发模式（前后端双热重载）

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
cd frontend
npm install
npm run dev
```

- 前端热重载：`http://localhost:5173`（Vite 自动代理 `/api/*` 至 `http://127.0.0.1:${DEV_API_PORT:-8000}`）。
- 后端 `api` 已挂载 `./backend/app` 并开启 `uvicorn --reload`；修改 `worker` 后执行 `docker compose -f docker-compose.yml -f docker-compose.dev.yml restart worker`。

---

## 4. 常用运维与排障

```bash
# 查看状态与日志
docker compose ps
docker compose logs --tail 80 api worker pot-provider web

# 管理员 CLI
docker compose exec api python -m app.cli list-admins
docker compose exec api python -m app.cli demote-admin user@example.com
```

| 现象 | 排查要点 |
| --- | --- |
| 从旧版本升级 | `v2.2.0` 起已将数据库迁移整合为单一基线 `001_initial_schema.sql`（不兼容 `v2.1.x` 及更早版本的数据库卷），请执行 `docker compose down -v` 全新初始化。 |
| 导入提示 `NO_ENABLED_MODEL` | 当前用户没有已启用的视频处理模型，请进入「模型管理」新增并测试连通。 |
| 任务提示 `ASR_PROVIDER_REQUIRED` | 视频无字幕且未开启「结合画面」，需要启用一个 ASR 供应商，或勾选「结合画面」。 |
| YouTube 导入受限 | 检查 `YOUTUBE_PROXY`（Docker 内使用 `host.docker.internal`）、`pot-provider` 日志与可选 `YOUTUBE_COOKIES_FILE`。 |
| 端口 `8080` 被占用 | 在 `.env` 修改 `APP_PORT=18081` 后重新 `docker compose up -d`。 |

---

## 5. 生产部署检查清单

面向公网部署时，请在 `.env` 中核对以下关键配置：

- `AUTH_COOKIE_SECURE=true`：强制通过 HTTPS 下发会话 Cookie（需前置 TLS 反向代理）。
- `AUTH_ALLOWED_ORIGINS=https://your-domain.example`：仅允许实际前端访问域名（逗号分隔）。
- `MODEL_SECRET_ENCRYPTION_KEY=<随机高熵密钥>`：生产模式下必填，用于 Fernet 加密模型供应商 API Key。
- **外部 PostgreSQL 与 S3 存储**：替换 `VSA_DB_*`（或 `DATABASE_URL`）及 `S3_ENDPOINT_URL`、`S3_BUCKET`、`S3_ACCESS_KEY`、`S3_SECRET_KEY`、`S3_REGION`、`S3_ADDRESSING_STYLE` 为托管实例与独立强凭据。
