# 用 Redis 开发一个聊天室网站

课程实训项目一。当前完成昵称登录与会话（F1/F2）、最近消息首屏（F3）、发送与 120 秒重复限制（F4）、在线状态与心跳（F5）、历史分页（F6）、热窗口容量（F7）、Redis 热消息异步归档、Redis 重建与对账、MySQL 故障降级，以及并发与 P95 性能验收。GitHub 推送和最终打包留到下一阶段。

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
.\.venv\Scripts\python.exe -m tests.acceptance_recovery
.\.venv\Scripts\python.exe -m tests.acceptance_performance
```

- `acceptance_messages` 覆盖 F3/F4/F5 与异步归档，并重跑第一阶段 3 项。
- `acceptance_history` 覆盖 F6/F7：300 条消息、热窗口上限、连续翻页、游标稳定性和最早页提示。
- `acceptance_recovery` 覆盖 Redis 重建对账、MySQL 故障降级、发送进程强杀和归档重启顺序。
- `acceptance_performance` 使用独立数据库和 Redis 前缀，覆盖 10 线程 × 10 轮昵称唯一与重复限流、发送 P95、发送到 MySQL 时延；结束后自动清理隔离数据。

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
| `online` | Set | 在线昵称 |
| `activity` | Hash | 昵称最近活跃时间 |
| `dedup:<nickname>:<sha256>` | String | 120 秒重复内容标记 |
