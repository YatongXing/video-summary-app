# 使用真实模型与模块化 ASR 处理视频

本指南适用于本地、Bilibili 与 YouTube 视频的真实摘要模型（`qwen3.8-omni-flash`、`qwen3.8-flash`、`deepseek-v4.1-flash-1214`）与模块化离线 ASR 文件转写模型。所有摘要模型现已统一走同一套标准 Chat Completions 请求链路（不再发送 Omni 专属的 `modalities`、`vl_high_resolution_images` 与 `enable_search` 参数）：本地视频在工作区抽取最多 12 张 JPEG 关键帧（每张 ≤ 192 KiB）并将首音轨压缩为 16 kHz AAC/M4A，仅音轨通过千问平台临时 OSS（`GET /api/v1/uploads?action=getPolicy`）直传获取 `oss://dashscope-instant/...` 短时链接并提交所选 ASR 模型异步转写；Bilibili / YouTube「结合画面」同样采用最多 12 张拼图、4 MiB 请求上限，多批时先提取 `visual_facts_only=True`（关闭思考）JSON 事实再做最终汇总。

内置可选的 4 个异步文件转写 ASR 模型（启动时会自动作为 `built-in` 供应商迁移至前端 **模型管理** 页面，也可通过 `.env` 中的 `ASR_MODEL` 与 `AVAILABLE_ASR_MODELS` 自定义默认项和开放列表；管理员在前端覆盖保存 Key 前，运行时回退读取 `.env` 中的 `DASHSCOPE_API_KEY`）：
- `qwen-audio-3.1-asr-flash-filetrans`（默认）
- `qwen-audio-3.0-asr-flash-filetrans`
- `fun-asr`
- `fun-asr-flash-2026-06-15`

除了内置 DashScope 供应商，`v2.0.0` 起还可在前端 **模型管理** 页面新增自定义供应商：
- **视频处理模型**：走 OpenAI 兼容 `/chat/completions`，提供「支持视觉输入（画面帧）」开关（兼容纯文本 API），默认不发送 DashScope 专属的 `enable_thinking` 参数。
- **ASR 语音转写模型**：支持 **OpenAI 兼容（`/audio/transcriptions`）**（超过 20 MiB 或 15 分钟自动使用 `ffmpeg` 分片并拼接时间戳）与 **DashScope 异步文件转写** 两种协议；测试连通时会自动拉取 `/models` 并按语音关键词智能过滤（DashScope 会与内置 4 个预设合并，OpenAI 兼容在无命中时回退展示全部模型）。

首次部署请按[从这里开始](../GETTING_STARTED.md)在项目配置中填写按量 `DASHSCOPE_API_KEY`。

## 传输边界与费用说明

- **输入格式与上限**：应用本地上传入口接收不超过 2 GB（2,000,000,000 字节）、最长 2 小时的多格式视频（`.mp4`、`.mov`、`.mkv`、`.webm`、`.avi`、`.flv`、`.ts`、`.m4v`；支持 H.264/HEVC/VP9/AV1 视频与 AAC/MP3/Opus/FLAC 或无音轨）。Bilibili 轻量模式优先平台字幕或 ≤64 MiB 独立音轨，勾选「结合画面」时媒体上限 256 MiB（兼容标准 443 与 `*.bilivideo.com` / `*.bilivideo.cn` 高位 HTTPS CDN 端口）。YouTube 轻量模式优先多语种平台字幕（人工字幕优先、其次原声自动字幕，`json3` 优先 / `vtt` 兜底），无有效字幕时取 ≤64 MiB 独立音轨走 ASR；勾选「结合画面」时优先 `≤720p` 且 ≤256 MiB 的流（超限自动向 `480p`/`360p` 降级），并按编码自动无损封装为 `.mp4` 或 `.mkv`；可选配置 `YOUTUBE_PROXY` 与只读 `YOUTUBE_COOKIES_FILE`（Worker 按任务拷贝使用）。
- **思考、容错与断点复用**：各摘要模型在多批视觉事实提取阶段（`visual_facts_only=True`）关闭思考并输出 JSON 事实；批次提取通过 `VISUAL_BATCH_CONCURRENCY`（默认 `3`）并发执行，单批内个别异常或越界条目会被过滤告警（保留至少 1 条合法视觉事实即可继续）。Bilibili「结合画面」模式会持久化 ASR 转写与已完成批次的 `visual_facts`，手动重试时自动跳过已完成阶段，不暗中重发付费请求。最终单语 Markdown 笔记生成阶段开启思考（`enable_thinking=True`），流式读取仅保留 `content` 正文。ASR 复用 `DASHSCOPE_BASE_URL` 主机名（默认 `maas.qianwenaiapi.com`），单次 HTTP 与 OSS 上传超时 `30s` 并内置瞬态重试，整体超时 `600s`；摘要请求等待预算由 `SUMMARY_TIMEOUT_SECONDS` 控制（兼容旧变量 `DEEPSEEK_SUMMARY_TIMEOUT_SECONDS`，默认 `3600` 秒）。超时后先核对控制台用量，再决定是否手动重试。
- **临时副本清理边界**：千问平台临时 OSS 音频对象（`oss://dashscope-instant/...`）按供应商规则在 **48 小时**后自然到期清理，删除任务不会即时物理删除平台临时副本；供应商处理副本保留遵守各自平台规则。[千问文档](https://platform.qianwenai.com/docs/developer-guides/multimodal/vision) · [Qwen3.8-Omni-Flash](https://help.aliyun.com/zh/model-studio/qwen-omni)

## 配置方法

使用根目录 `docker-compose.yml` 一键部署时，只需在根目录 `.env` 填入按量 `DASHSCOPE_API_KEY` 即可自动启用真实模型与模块化 ASR（如需关闭可选模型，可设 `DEEPSEEK_ENABLED=false` 或 `QWEN_FLASH_ENABLED=false`；也可通过 `DEEPSEEK_MODEL` / `QWEN_FLASH_MODEL` / `ASR_MODEL` / `AVAILABLE_ASR_MODELS` 覆盖模型快照）。默认 `WORKER_PROCESSOR_MODE=auto` 与 `MODEL_CALLS_ENABLED=auto` 会根据是否存在 `DASHSCOPE_API_KEY` 自动切换离线/真实模型模式：

~~~dotenv
DASHSCOPE_API_KEY=
DASHSCOPE_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
QWEN_MODEL=qwen3.8-omni-flash
~~~

一键部署操作见[从这里开始](../GETTING_STARTED.md)。
