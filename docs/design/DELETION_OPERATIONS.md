# 删除、清理与维护设计

本文定义任务删除、独立控制、物理清理、审计与受控维护。现行读取规则见[架构](../ARCHITECTURE.md#内容权限与管理接口)，日常操作见[本机运维](../../deploy/README.md)。

## 1. 删除接受与内容边界

有效会话/CSRF/所有权检查，管理员只能删除自己任务。源用户→任务锁序；先由 `deletion_control` 原子持久化并 `fsync` 独立无内容删除意图，同事务设置任务删除栅栏、`lease_generation` 失效、取消排队/后续重试，并创建/复用 cleanup job 与审计事件。已有 job 早返回/重放也补齐授权失效。

提交后 202 仅返回 `{id, task_id, accepted: true}` 最小接受响应，任务立即移出列表，所有 owner/admin 内容、导出与续传读取拒绝。意图已落盘而 SQL 失败返回 503/结果未知时，仍阻断读取、生成与发布并由重放补齐，不得移除意图恢复访问。排队中删除不扣额度，处理中主动删除按原取消不退已扣额度，幂等不重复结算；30 天到期也同步终止请求。

清理覆盖原片、音频、帧/截图/片段、临时文件、工作区、单语 Markdown 笔记、任务字幕（`subtitles` 与 `bilibili_transcript`）及 SQL/JSON 导出资产。只有应用实际受控资产逐项验证完成才标成功，不影响其他任务；不承诺下载副本、供应商副本或存储介质历史字节收回。千问平台临时音轨按供应商声明在 48 小时有效期后自动到期清理，应用不会将其登记为已确认物理删除；供应商处理副本按其适用政策处理。

## 2. 受控生产停止与锁边界

保留 checkpoint 正常取消、受控 `Popen` 停止/kill/wait；线程返回、父进程退出与 lease 超时均不单独构成全部生产者停止证明。不新增容器调度或复杂进程管理系统。

Linux Docker 本地共享控制卷 `locks` 子目录为每 task 维护稳定 inode 锁文件：生产者 `SH` 锁覆盖目录创建、下载/预处理及所有可能写入的子/后代进程；`FFmpeg`/`ffprobe` 通过 `media_exec` 显式 `pass_fds` 继承同一 open-file-description，父进程不得提前 `LOCK_UN`。生产先取 `SH` 再进入短 DB 事务或 `fenced_write`，`queue` 领取事务先结束；禁止持 DB 行锁等待 `flock`。

清理非阻塞取 task `EX`，拿不到则等待/诊断，不清物理资产、不标完成。拿到后仍复核归属、代次/意图与可信登记。锁文件不在待清理工作区，不在运行时 `unlink`/重建。`recover_workspaces`/遗留目录清理共用规则；`finally` 仅清自己已停子进程的独占工作区，不宣告整任务完成、不绕过跨任务隔离。

回归使用真实 Linux Docker 双容器及共享本地命名卷、实际 `FFmpeg`/`ffprobe` 验证父 `SIGKILL` 子仍写、FD 继承、稳定 inode/替换负例、清理互斥、并发生产、旧 I/O、重启/暂停/DB 失联及锁序。未知生产者先隔离/排空，由部署者确认服务及后代已停。

生产系统全局并发 `N` 可配置，普通用户同时 1 个、FIFO/唯一越过及配额/退款/重试不变；`N>=2` 的跨用户生产与删 A 不伤 B 经隔离实证。全局清理并发 1 只限清理 I/O，不将视频处理串行化。停止无法证明时保留不可读/不可发布和未完成信号，超 30 天实际未清须报告未达标。

## 3. 四态、最小控制与执行（字段见 §7）

持久四态：`PENDING`、`RETRY_WAIT`、`BLOCKED`、`COMPLETED`。`BLOCKED` 原因至少区分 `CONFIG`、`UNSAFE`、`LEGACY_APPROVAL`、`PRODUCER_UNKNOWN`，不自动解除危险状态。

清理作业保留身份/任务归属、原始 `started_at`、`attempt_count`、连续暂时失败次数 `consecutive_failures`、`last_physical_started_at`/`next_attempt_at`、脱敏错误与单 `job_version`；保留 `online_completed_at` 与整体 `completed_at`、可信资产定位、受控 `BACKUP` 审批和逐资产验证。`job_version` 仅保护陈旧维护更新，不是租约或停止证明。

全局稳定清理 `EX` → task `EX` → 源用户/任务/job 短 DB；全局锁覆盖完整 I/O 与验证，所有后台清理入口共用，后继者必须实际取得物理锁，不能凭 DB 断连/超时接管。生产只取 task `SH` → 短 DB，无反向等待全局锁，不持 DB 行锁跨网络 I/O。

取可信不可变资产定位 → 外部幂等删除 → 实际验证 → 短事务重新锁 job、读当前版本/状态，不能用 I/O 前快照覆盖调度/BLOCKED 变更；结果仅写已核验资产。DB 不可用不记成功，恢复后重验。已成功资产不因另项失败回滚，SQL 正文可独立先清。

资产位置均以可信复合登记核实；错误 backend/bucket/key/version、路径逃逸/链接/未知生产者停止涉及删除；`NoSuchBucket` 是配置错误，不是目标不存在。版本化对象须核实受控版本，`delete marker` 不足；目录要安全根、非跟随链接和生产停止证明。导入暂存与工作区回收遵循归属边界，不整 bucket 清空。

外部 `BACKUP` 资产未获审批时继续安全在线清理；仅在线资产已完成且剩余唯一障碍为 `BACKUP` 审批时进入 `BLOCKED/LEGACY_APPROVAL`。整体完成含全部适用受控资产，仅在线完成不替代。

## 4. 持久重试与最低故障发现

| 项 | 参数与语义 |
| --- | --- |
| 轮询/首次 | poll 5 秒；首次尽快调度但不绕过生产停止，每轮先非 force 重放独立 intent，SQL 提交失败可在后续轮补齐而无需重启。 |
| 暂时失败 | 第 `n` 轮失败后 `min(3600, 60×2^(n-1))` 秒，加 0～20% 正 jitter 后封顶 3600；每轮最多加 `n` 一次。 |
| 频率/并发 | 同 job 物理轮次至少 60 秒；单机全局清理并发 1；CLI/重启不得重置。 |
| 执行预算 | 每轮 20 资产或 30 秒后不启新 I/O（逐次外部调用检查，不只在资产边界）；续轮不算失败，部分成功/预算耗尽不清失败 `n`。全部当前可执行在线资产无错验证完成才归零。 |
| S3 | connect 3 秒/read 10 秒，关闭隐藏重试，删除/验证 10 调用/秒、burst 10；成功资产不重复删。 |
| 持续故障 | 第 5 次连续暂时失败或从请求 >30 分钟未完任一触发；危险/配置问题立即信号。 |
| 进度/发现 | 独立 `health` 看真实 `last_loop_completed`/`active_io_started`，>60 秒无进度、缺失/读错/依赖未知均非健康；重复信号最多 5 分钟一条，维护循环异常同类日志至少 300 秒间隔。 |
| 期限 | 任务自创建 30 天；删除审计各事件 90 天到期首次维护轮次清，延迟可见不可续期。 |

`TRANSIENT` 自动退避，`CONFIG` 核验后受控重排，`UNSAFE`/未知归属停止；已知生产锁忙只等待、不增加存储失败次数 `n`。`cleanup_alerts` + 结构化脱敏日志 + 独立 `health` 提供最低发现能力，不建独立告警服务。控制卷 `runtime` 子目录原子进度文件不放在 `journal` 根部 `*.json`，避免被重放器误读；活性心跳不等于扫描进展。

## 5. `status` / `health` / `retry` 维护入口

| 维护入口 | 权限与副作用 |
| --- | --- |
| `status --job-id UUID [--details]` | 合并诊断，只读状态/内部 ID/分类/版本/计数/时间，不输出内容、凭据或任意路径。 |
| `health` | 只读活性/真实进度/持续故障与依赖未知；不把连接成功当健康。 |
| `retry --job-id UUID --expected-version N --reason STORAGE_RECOVERED` | 维护环境重新核验后仅安全重新排队，不同步强删。 |

运行/维护两类 DB 权限，不另设默认 ops 角色。maintenance 凭据只给受控一次性环境，不挂 API/Worker、不由普通管理员 Cookie 调用；`health` 可用运行身份作只读查询。维护 owner 是受信部署者，记录可证明部署实例/维护角色/容器 UID。

`retry` 先非阻塞全局清理锁再短 DB 锁，核验 `expected job_version` 与可恢复配置阻塞；已排队/等退避不提早 `next_attempt`、不重置首次时间/失败数。实际重排、版本 +1 和 90 天无内容审计同事务，审计失败全回滚且无先行 I/O。重复/陈旧操作无额外副作用，版本冲突返回状态 5。

`UNSAFE`、未知生产者、`LEGACY_APPROVAL` 不能通过 `retry` 直接解除；修复/批准须证据和专项授权。无 `force`/`mark-complete`/`skip-owner-check`/任意路径/任意 SQL 接口。命令成功只表示检查或调度，不代表实际清完。退出码沿用 0 确认、2 需处理/安全拒绝、3 参数、4 依赖未知、5 版本冲突。

## 6. 审计、完成与外部副本边界

每事件 90 天保留最小必要 ID 快照、操作/事件及请求/完成时间、结果/错误分类，无视频/摘要/文件名/凭据。未完成 job/资产保留最小控制至完成或专项解决，不冒充成功；完成后收缩不再必要的定位与内容型详情。

独立删除意图、`identity` 与重放保留，取消备份不删除 `deletion_control` 卷。外部历史副本须清点隔离核实并获专项批准后清理；原删除后 30 天义务不擅自延长，未达标须报告。

## 7. 数据、锁和维护接口

`001`～`016` 保持已发布的原始字节。真实业务数据迁移、外部副本处置和恢复开放须单独授权。

### 7.1 数据结构与冻结定位

- `cleanup_jobs`（`011_cr_cleanup.sql`）：保留 `id`/`task_id`/`user_id`/`started_at`/`attempt_count`/`next_attempt_at`/`completed_at`/`last_error_kind`/`last_error_code` 与 `job_version`（`bigint` 默认 `0`）、`consecutive_failures`（`integer` 默认 `0`）、`last_physical_started_at`、`online_completed_at`、`blocked_reason`。
- 四态为 `PENDING`/`RETRY_WAIT`/`BLOCKED`/`COMPLETED`；`BLOCKED` 原因区分 `CONFIG`/`UNSAFE`/`LEGACY_APPROVAL`/`PRODUCER_UNKNOWN`。`COMPLETED` 必须同时具备 `online_completed_at` 与 `completed_at`，其他状态 `completed_at` 为空；计数与版本号非负。所有执行与维护更新推进单 `job_version`，I/O 后重锁重读，版本变化不能覆盖新调度或阻塞状态。
- `media_assets` 保留唯一 `storage_key` 与复合 `task`/`user` 外键，以及 `storage_backend`、`storage_bucket`、`storage_version`、`cleanup_approved_at`。`backend` 取 `DB` 或绑定安全位置的 `WORKSPACE:<root path/dev/inode SHA256>`、`S3:<规范 endpoint SHA256>`。`DB`/`WORKSPACE` 不填 bucket/version；新 S3 上传登记实际 backend/bucket 及可确认 version。运行时不得改写资产 id/task/user/kind/key/backend/bucket/version，只允许更新清理进度；`BACKUP` 审批仅受控维护 owner 可登记。
- `input_imports` 冻结记录 `storage_backend`/`storage_bucket`/`storage_version` 及 `staging_backend`，在 `begin_import` 写入并在入库前复核，运行时不可改写位置元组。
- 外部 `BACKUP` 资产在获逐资产批准前不物理删除，不依赖整库开关标记，不阻断新任务应用资产的在线完成判定。

### 7.2 生产、控制原语与物理锁接口

- `app/control_plane.py` 提供 `JournalError`、`optional_root`、`control_root`、`runtime_dir`、`read_json_nosymlink` 与 `atomic_write_json`，由 `deployment`、`maintenance`、`deletion_control` 与 `cleanup` 共享，禁止对控制路径跟随符号链接。
- `app/task_locks.py` 提供 `producer(task_id)`（取得 `SH`）、`exclusive(task_id)`（非阻塞 `EX`）与 `cleanup_global()`（非阻塞全局 `EX`）；忙抛 `LockBusy`，依赖或归属失信抛 `LockUnsafe`。`inherited_fds()` 仅提供当前生产作用域 FD，供 `media_exec.run_media_command` 在调用 `FFmpeg`/`ffprobe` 时 `pass_fds`。
- task `SH` 覆盖整个处理周期（目录创建、下载、媒体预处理及后代）；Worker 领取提交后取 `SH`，生产不得持 DB 锁等 `flock`。锁文件在控制卷 `locks` 下永久保留，只关闭不 `LOCK_UN`，通过硬链接 `anchor` 与 `fstat`/`lstat` 检测替换并拒绝链接逃逸。
- 控制卷 `runtime/producer-ready` 绑定 `deployment_id`，仅在部署者确认服务及后代已排空后离线建立；缺失或失信判定为 `PRODUCER_UNKNOWN`，禁止物理清理。

### 7.3 清理维护实现边界

- `app/cleanup.py` 暴露 `process_job(job_id)`、`run_once()`、`job_receipt`、`lock_job`、`record_deletion_audit`、`s3_call` 与 `delete_verified_object`；非现行关闭端点由 `app/retired_routes.py` 统一鉴权并在写操作校验 CSRF 后返回 `410`。
- S3 删除以冻结登记的 bucket/backend/version 为界，先核查 bucket 存在，不把 `NoSuchBucket`/403 当不存在；版本化 `Enabled`/`Suspended` 或非 `null` 版本先按 `CONFIG` 停止，新上传亦拒绝此类版本化配置。未完成 multipart 在全局/生产互斥下按冻结 bucket 及 exact key 分页核实并仅 abort 严格匹配 upload 后复验。
- SQL 内容可独立先清；每项外部 I/O 后复核资产与最新 job 并保存已验证进度，遵循 20 资产/30 秒与最短 60 秒轮次预算。
- `app/cleanup_ops.py` 仅提供 `status`/`health`/`retry` 三个维护入口，输出内部 ID/固定分类/计数时间版本，不打印路径/key/内容或异常堆栈。维护连接显式独立注入并校验实际数据库角色；`retry` 审计同事务持久化 deployment UUID、PG role OID、Linux UID 及固定 `STORAGE_RECOVERED` 分类码。
- `cleanup_alerts` + 脱敏日志与 `runtime` 原子进度文件提供最低故障发现：只有持有全局 `EX` 的物理执行者写/清 `active-I/O` 标记，独立于 `loop-completed` 扫描标记；`health` 独立读取并校验 >60 秒无进展及持久故障。
- 审计事件自事件时间起 90 天清理，未完成控制不随审计过期删除；完成定位从 `completed_at` 起最多留 90 天用于受控重核并在校验完成后收缩。`import` 的 `CLEANUP_REQUIRED` 与持续失败同步纳入 `health` 与固定分类信号。
