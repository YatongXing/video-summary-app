# Video Summary App 文档

[项目首页](../README.md)

| 主题 | 现行入口 |
| --- | --- |
| 新用户入门 | [从这里开始](GETTING_STARTED.md) · [依赖安装与自检](DEPENDENCIES.md) |
| 产品与范围 | [产品需求](PRD.md) · [用户故事](product/USER_STORIES.md) |
| 架构与安全 | [架构](ARCHITECTURE.md) · [删除、清理与维护设计](design/DELETION_OPERATIONS.md) |
| 验收与测试 | [验收标准](AC.md) · [端到端测试计划](E2E_TEST_PLAN.md) · [质量评估](testing/QUALITY_EVALUATION.md) |
| 使用与运维 | [本机部署与运维](../deploy/README.md) · [资源保留与退役规则](../AGENTS.md#本机部署资源保留与退役) · [千问临时传输与模型配置指南](guides/QWEN_OSS.md) |

现行模型行为见[模型流程](ARCHITECTURE.md#4-输入模型与输出流程)，正式 014 配置、维护和回退见[部署指南](../deploy/README.md#stage-c-014-正式运维)，已执行验证和待验收范围见[实测验证记录](E2E_TEST_PLAN.md#实测验证记录)。

## 架构决策

- [ADR-001 模块化应用与持久队列](adr/ADR-001-modular-app-queue-worker.md)
- [ADR-002 队列越过条件](adr/ADR-002-conditional-bypass.md)
- [ADR-003 关联评测清理](adr/ADR-003-linked-evaluation-cleanup.md)
- [ADR-004 MVP 架构基线](adr/ADR-004-approved-mvp-architecture-baseline.md)
- [ADR-005 删除、内容访问与备份边界](adr/ADR-005-cr-001-deletion-troubleshooting.md)

## 构建验证指纹

- [冻结基线指纹](baseline/cr-wp07a-fingerprints.json)：记录 `001`～`011` 冻结数据库迁移及前端基线的 SHA-256 校验值，供隔离构建与迁移核对使用。
- [014 迁移与运行模块指纹](baseline/stage-c-014-fingerprints.json)：记录 `001`～`014` 全部迁移及关键运行模块的 SHA-256 校验值，供 `verify_s3_12.py` 与升级校验工具核对。

## Bilibili 导入与专项边界

- 产品要求见 [PRD Bilibili 导入与结果展示](PRD.md#bilibili-导入与结果展示)。
- 网络隔离、下载与视觉取样边界见 [架构 Bilibili 导入与下载边界](ARCHITECTURE.md#bilibili-导入与下载边界) 与 [容量评估](design/STAGE_C_LIMITS.md)。
- 运维构建与升级演练见 [发布与升级演练](../deploy/README.md#发布与升级演练)。
- 专项断言与实测范围见 [Bilibili 与视觉路径专项回归](E2E_TEST_PLAN.md#bilibili-与视觉路径专项回归) 与 [实测验证记录](E2E_TEST_PLAN.md#实测验证记录)。
