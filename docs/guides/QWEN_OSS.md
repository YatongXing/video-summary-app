# 使用真实千问处理视频

本指南适用于本地与 Bilibili 视频的真实千问（`qwen3.8-omni-flash`）与 DeepSeek（`deepseek-v4.1-flash`）模型路径。两条路径已完全对齐：本地视频在工作区抽取最多 12 张 JPEG 关键帧（每张 ≤ 192 KiB）并将首音轨压缩为 16 kHz AAC/M4A，仅音轨通过千问平台临时 OSS（`GET /api/v1/uploads?action=getPolicy`）直传获取 `oss://dashscope-instant/...` 短时链接并提交 `qwen-audio-3.1-asr-flash-filetrans` 异步 ASR；Bilibili「结合画面」同样采用最多 12 张拼图、4 MiB 请求上限，多批时先提取 `visual_facts_only=True`（关闭思考）JSON 事实再做最终汇总。

首次部署请按[从这里开始](../GETTING_STARTED.md)在项目配置中填写按量 `DASHSCOPE_API_KEY`。

## 传输边界与费用说明

- **输入格式与上限**：应用本地上传入口接收不超过 2 GB（2,000,000,000 字节）、最长 2 小时的 MP4/MOV（H.264 视频，AAC 或 MP3 音轨）。Bilibili 轻量模式优先平台字幕或 ≤64 MiB 独立音轨，勾选「结合画面」时媒体上限 256 MiB。
- **思考与预算**：`qwen3.8-omni-flash` 在多批视觉事实提取阶段（`visual_facts_only=True`）关闭思考并输出 JSON 事实；最终单语 Markdown 笔记生成阶段开启思考（`enable_thinking=True`），流式读取仅保留 `content` 正文。ASR 阶段超时 600 秒；摘要请求等待预算由 `DEEPSEEK_SUMMARY_TIMEOUT_SECONDS` 控制（默认 3600 秒），不自动重发。超时后先核对千问控制台用量，再决定是否手动重试。
- **临时副本清理边界**：千问平台临时 OSS 音频对象（`oss://dashscope-instant/...`）按供应商规则在 **48 小时**后自然到期清理，删除任务不会即时物理删除平台临时副本；供应商处理副本保留遵守各自平台规则。[千问文档](https://platform.qianwenai.com/docs/developer-guides/multimodal/vision) · [Qwen3.8-Omni-Flash](https://help.aliyun.com/zh/model-studio/qwen-omni)

## 配置方法

使用根目录 `docker-compose.yml` 一键部署时，只需在根目录 `.env` 填入按量 `DASHSCOPE_API_KEY` 即可自动启用真实千问与 DeepSeek（如仅需启用 Qwen，可设 `DEEPSEEK_ENABLED=false`；默认 `WORKER_PROCESSOR_MODE=auto` 与 `MODEL_CALLS_ENABLED=auto` 会根据是否存在 `DASHSCOPE_API_KEY` 自动切换离线/真实模型模式）。

正式实例 `vsa-local` 共用同一 `docker-compose.yml`，在仓库外私密 `vsa-local.env` 中显式固定 `WORKER_PROCESSOR_MODE=qwen`、`MODEL_CALLS_ENABLED=true` 与 `DEEPSEEK_ENABLED=true`：

~~~dotenv
DASHSCOPE_API_KEY=
DASHSCOPE_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
QWEN_MODEL=qwen3.8-omni-flash
~~~

一键部署操作见[从这里开始](../GETTING_STARTED.md)，正式实例入口和就绪检查见[本机运维](../../deploy/README.md)。
