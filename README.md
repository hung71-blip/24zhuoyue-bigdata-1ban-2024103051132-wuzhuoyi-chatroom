# 用 Redis 开发一个聊天室网站

课程实训项目一，最终交付版。已完成昵称登录与会话（F1/F2）、最近消息首屏（F3）、发送与 120 秒重复限制（F4）、在线状态与心跳（F5）、历史分页（F6）、热窗口容量（F7）、Redis 热消息异步归档、Redis 重建与对账、MySQL 故障降级，以及并发与 P95 性能验收。

## 项目简介

本项目用 Flask、Redis 和 MySQL 实现一个支持昵称登录的聊天室网站。Redis 承担高频读写和易失状态，包括昵称占位、会话、热消息窗口、待归档队列、在线成员和 120 秒去重标记；MySQL 承担权威持久化，包括账号、消息归档和登录/登出审计。消息先原子写入 Redis，再由独立归档程序批量写入 MySQL，读写路径分离。V3 起聊天室通过 SSE 实时推送新消息，断线重连后按幂等键补拉漏掉的消息，且不会覆盖正在输入的内容。

## 系统架构

```text
浏览器
  ↓ Cookie 会话
Flask 视图层（src/app.py）
  ↓ 只调用服务层
AuthService / ChatService（src/services.py）
  ├─ RealtimeService → RedisStorage → Redis
  │    昵称、会话、热消息、待归档、在线、去重
  └─ PersistentService → MySQLStorage → MySQL
       账号、消息归档、审计、历史分页

浏览器 ← SSE /stream ← ChatService.read_since（按幂等键补拉）

后台归档程序（src/archiver.py）
  Redis messages:pending → MySQL messages（同一幂等键）
```

详细数据流、故障分支和恢复边界见 [docs/architecture.md](docs/architecture.md)。

## 两库分工

| 能力 | Redis | MySQL |
|---|---|---|
| 昵称唯一性 | `SADD` 原子占位，快速拒绝重复 | `accounts.nickname` 唯一约束最终裁决 |
| 登录会话 | `session:<token>`，1800 秒滑动过期 | 不保存会话 |
| 消息写入 | 热窗口 `messages:hot` + 待归档 `messages:pending` | 后台归档落库，幂等键唯一 |
| 消息读取 | 首屏最近 20 条优先读热窗口 | 热窗口为空时回源最近 200 条；历史分页直接查 MySQL |
| 在线状态 | `online` + `activity`，600 秒超时清理 | 不保存在线状态 |
| 审计 | 不保存 | `audit_logs` 保存登录和登出 |
| 故障恢复 | 昵称集合和热窗口可从 MySQL 重建 | 权威数据，不依赖 Redis |

## Trae 使用

1. 在 Trae 中打开本项目目录，终端默认进入项目根目录。
2. 使用项目虚拟环境解释器 `.venv\Scripts\python.exe`，依赖清单见 `requirements.txt`。
3. Git 通过 Trae 设置 `git.path` 指向 `D:\Git\cmd\git.exe`，并在终端 `PATH` 中加入 `D:\Git\cmd`；新开终端后可用 `git --version` 验证。
4. 在 Trae 终端按“安装 → 配置凭据 → 初始化双库 → 启动 Web → 启动归档 → 运行验收”的顺序执行下文命令。
5. 所有验收输出保存在 [docs/acceptance.md](docs/acceptance.md)，可直接对照截图。

## 验收对照

| 功能/指标 | 实现位置 | 验收证据 | 结果 |
|---|---|---|---|
| 昵称登录、会话 30 分钟 | `src/services.py` 的 `AuthService` | `tests/acceptance_login.py` | 3/3 通过 |
| 最近 20 条首屏 | `ChatService.read_recent` | `tests/acceptance_messages.py` | 通过 |
| 500 字边界、120 秒重复限流 | `ChatService.send` + Redis Lua | `tests/acceptance_messages.py` | 通过 |
| 在线、心跳、登出、10 分钟超时 | `ChatService` 在线方法 | `tests/acceptance_messages.py` | 通过 |
| 历史分页与游标稳定性 | `ChatService.read_history` | `tests/acceptance_history.py` | 40 页无重无漏 |
| 热窗口 200 条与归档完整性 | `src/archiver.py` | `tests/acceptance_history.py` | 300/300 对账 |
| Redis 重建与对账 | `src/rebuild_redis.py` | `tests/acceptance_recovery.py` | 两项差异均为 0 |
| MySQL 故障降级与恢复 | `src/app.py` 错误处理 | `tests/acceptance_recovery.py` | 通过 |
| 10×10 并发、P95、落库时延 | 服务层与归档程序 | `tests/acceptance_performance.py` | 全部达标 |

完整实测数据和截图位置见 [docs/acceptance.md](docs/acceptance.md)，纸质报告与答辩提纲见 [docs/report-and-defense.md](docs/report-and-defense.md)。

## 技术栈

- Python 3.13、Flask 2.x、Jinja2
- MySQL 8.0、PyMySQL
- Redis 5.0、redis-py（显式使用 RESP2）
- 分层单体：视图层 → 服务层 → Redis/MySQL 存储层

## 安装

在 Trae 的 PowerShell 终端中执行：

```powershell
D:\python\python.exe -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

已有 `.venv` 时无需重建。

## 配置 MySQL 凭据

```powershell
.\.venv\Scripts\python.exe -m src.configure_env
```

命令会交互读取用户名和密码，密码不回显，也不会出现在命令参数中。验证成功后凭据写入本地 `.env`，该文件已被 `.gitignore` 忽略。`.env.example` 只提供配置占位值。

## 初始化双库

```powershell
.\.venv\Scripts\python.exe -m src.init_db
```

初始化脚本执行 `sql/001_init.sql`，创建项目专用数据库 `redis_chatroom`、账号表、消息表、审计表及指导书要求的约束和索引，然后验证 Redis 连接和键前缀 `redis_chatroom:`。

## 启动

需要两个终端：Web 服务和后台归档程序。

终端一，启动 Web 服务：

```powershell
.\.venv\Scripts\python.exe -m src.app
```

访问 `http://127.0.0.1:5000/login`。聊天室页可进入“查看历史消息”，历史分页地址为 `http://127.0.0.1:5000/history`，每页 20 条，按主键游标向前翻页。

终端二，启动归档程序：

```powershell
.\.venv\Scripts\python.exe -m src.archiver
```

归档程序每 0.5 秒从 Redis 的 `messages:pending` 批量取走消息，用与 Redis 消息体相同的幂等键写入 MySQL；MySQL 唯一约束保证重复归档被忽略。进程重启时会先把 `messages:processing` 中的在途消息按原顺序放回待归档队列。

查看归档状态（入库数、恢复数、失败次数和积压量）：

```powershell
.\.venv\Scripts\python.exe -m src.archiver --stats
```

只执行一轮归档并退出（用于手动补写）：

```powershell
.\.venv\Scripts\python.exe -m src.archiver --once
```

## 关键配置

配置从本地 `.env` 读取，占位值见 `.env.example`。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MESSAGE_HOT_WINDOW` | 200 | Redis 热消息窗口上限 |
| `MESSAGE_PAGE_SIZE` | 20 | 首屏消息条数 |
| `MESSAGE_MAX_LENGTH` | 500 | 单条消息最大字符数 |
| `DEDUP_WINDOW_SECONDS` | 120 | 相同昵称重复内容限制秒数 |
| `ONLINE_TIMEOUT_SECONDS` | 600 | 在线状态超时秒数 |
| `SESSION_TTL_SECONDS` | 1800 | 会话无操作过期秒数 |
| `ARCHIVE_BATCH_SIZE` | 100 | 单批归档条数 |
| `ARCHIVE_INTERVAL_SECONDS` | 0.5 | 归档轮询间隔 |

## 本轮验收

按阶段依次执行：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_login
.\.venv\Scripts\python.exe -m tests.acceptance_messages
.\.venv\Scripts\python.exe -m tests.acceptance_history
.\.venv\Scripts\python.exe -m tests.acceptance_realtime
.\.venv\Scripts\python.exe -m tests.acceptance_recovery
.\.venv\Scripts\python.exe -m tests.acceptance_archive_crash --require-stats
.\.venv\Scripts\python.exe -m tests.acceptance_performance
```

- `acceptance_messages` 覆盖 F3/F4/F5 与异步归档，并重跑第一阶段 3 项。
- `acceptance_history` 覆盖 F6/F7：300 条消息、热窗口上限、连续翻页、游标稳定性和最早页提示。
- `acceptance_realtime` 需要 Web 服务已在 5000 端口运行，覆盖真实 HTTP 的 SSE 补拉和 200 次发送 P95。
- `acceptance_recovery` 覆盖 Redis 重建对账、MySQL 故障降级、发送进程强杀和归档重启顺序。
- `acceptance_archive_crash` 使用隔离库和隔离 Redis 前缀，覆盖“在途未提交”和“已提交未确认”两个归档中断点，并校验 `archive:stats`。
- `acceptance_performance` 使用独立数据库和 Redis 前缀，覆盖 10 线程 × 10 轮昵称唯一与重复限流、发送 P95、发送到 MySQL 时延；结束后自动清理隔离数据。

V1/V2/V3 差异和验收证据见 [docs/iterations.md](docs/iterations.md)。

测试使用真实 Redis 和 MySQL，昵称以 `test_` 开头，每次运行生成独立测试数据。测试期间脚本会自行启停 `src.archiver` 子进程。

## Redis 重建与对账

从 MySQL 重建昵称占用集合和最近 200 条热消息：

```powershell
.\.venv\Scripts\python.exe -m src.rebuild_redis
```

隔离测试时可指定独立前缀和昵称模式，只操作测试范围内键：

```powershell
.\.venv\Scripts\python.exe -m src.rebuild_redis --prefix "redis_chatroom:rebuild_test:" --nickname-pattern "test_rebuild_%"
```

脚本会删除目标前缀下的 `nicknames` 和 `messages:hot` 后重建，并输出 `nickname_diff` 与 `hot_diff`，两者为 0 表示对账通过。可重建的是昵称占用集合和热消息窗口；会话令牌、在线集合、活跃时间和 120 秒去重标记属于易失状态，清空后需要重新登录或重新积累。

## Redis key 约定

统一前缀 `redis_chatroom:`。

| key | 类型 | 用途 |
|---|---|---|
| `nicknames` | Set | 昵称原子占位 |
| `session:<token>` | String | 会话令牌，1800 秒滑动过期 |
| `messages:hot` | List | 最近 200 条热消息 |
| `messages:pending` | List | 尚未归档的消息 |
| `messages:processing` | List | 归档中的在途消息 |
| `archive:stats` | Hash | 归档入库数、恢复数、失败次数和积压量 |
| `online` | Set | 在线昵称 |
| `activity` | Hash | 昵称最近活跃时间 |
| `dedup:<nickname>:<sha256>` | String | 120 秒重复内容标记 |

协作优化：补充运行说明与截图证据归档要求。（严浩鹏 2024103051135）
协作优化：补充运行说明与截图证据归档要求。（严浩鹏 2024103051135）
