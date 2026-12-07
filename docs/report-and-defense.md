# 纸质报告提纲与答辩提纲

## 一、纸质报告六部分提纲

### 1. 需求与验收对照

- 项目目标：用 Redis 开发聊天室网站，完成昵称登录、最近消息、发送与限流、在线状态、历史分页、容量与异步归档。
- 需求清单：F1/F2 登录与会话、F3 首屏、F4 发送限流、F5 在线、F6 历史分页、F7 容量与归档、Redis 重建、MySQL 降级、并发与性能。
- 对照表：需求、实现位置、验收脚本、真实结果、证据页码。
- 结论：九类验收全部通过；两阶段回归均通过。

### 2. 架构说明

- 分层单体：Flask 视图层 → 服务层 → Redis/MySQL 存储层。
- 视图层不直接访问数据库；`AuthService` 负责登录会话，`ChatService` 负责消息、在线和历史。
- 独立归档程序 `src/archiver.py` 负责 Redis 待归档队列到 MySQL 的批量落库。
- 配一张架构图：浏览器、Flask、AuthService/ChatService、Redis、MySQL、归档程序。

### 3. 数据架构说明

- MySQL 三表：`accounts`、`messages`、`audit_logs`，列出主键、唯一约束和索引。
- Redis key：`nicknames`、`session:<token>`、`messages:hot`、`messages:pending`、`messages:processing`、`online`、`activity`、`dedup:<nickname>:<sha256>`。
- 双库分工：MySQL 是账号和消息的权威存储；Redis 是热数据和易失状态。
- 关键约束：昵称唯一约束、消息幂等键唯一约束、`(nickname, id)` 复合索引。
- 写入流程：Lua 原子完成去重、热窗口裁剪、待归档入队；归档程序批量写 MySQL。
- 读取流程：首屏读热窗口，空时回源 200 条；历史直接查 MySQL，主键游标分页。
- 故障与恢复：Redis 重建边界、MySQL 降级矩阵、归档重启恢复。

### 4. 测试与结果

- 测试环境：Windows、Python 3.13.1、Flask 2.3.3、MySQL 8.0.44、Redis 5.0.14.1。
- 第一阶段：登录 200/1800 秒会话、10 路并发仅 1 次成功、删除令牌 302。
- 第二阶段：首屏 20 条、500/501 字边界、重复 429 与剩余秒数、10 路限流、在线与登出、超时与会话分离、热窗口 200。
- 第三阶段：300 条容量与 300/300 对账、40 页无重无漏、翻页期间新增消息稳定、Redis 重建两项差异 0。
- 故障：MySQL 错误端口降级、历史页 503 提示、恢复补写；应用进程强杀丢失 0 条、时间窗 2.47 秒；归档重启顺序稳定。
- 性能：10×10 并发；发送 P95 小数据 0.72ms、大数据 0.68ms；发送到 MySQL P95 567.60ms、最大 568.48ms。
- 实测口径必须保留：
  - MySQL 故障通过把连接端口改为 3307 模拟，不是停止本机 MySQL 服务。
  - 发送接口 P95 使用 Flask test client 在进程内测量，样本各 200 条。
  - 强杀测试针对发送应用进程，发送成功写入 Redis 后子进程立即 `os._exit(9)`。

### 5. 问题与改进

- 已解决问题一：PyMySQL 1.2.4 连接上下文只关闭不提交，改为显式 `commit/rollback`。
- 已解决问题二：归档恢复在途消息顺序错乱，改为 Lua 原子 `LPOP processing` + `RPUSH pending`。
- 已解决问题三：热窗口回填顺序与展示顺序，改为从 MySQL 最近 200 条按 `id DESC` 重建热窗口。
- 改进方向：Redis 增加 AOF/RDB 持久化评估；归档增加监控告警；历史分页增加按昵称筛选；登录增加密码或第三方认证。
- 局限性：Redis 自身数据丢失且尚未归档的消息无法从 MySQL 恢复；当前 120 秒去重和在线状态均为易失状态。

### 6. Trae 使用记录

- 在 Trae 中打开项目，使用内置终端创建和复用 `.venv`。
- 配置 Git：`git.path` 指向 `D:\Git\cmd\git.exe`，终端 `PATH` 加入 `D:\Git\cmd`。
- 使用 Trae 终端完成依赖安装、MySQL 交互凭据配置、双库初始化、Web 与归档程序启动、全部验收脚本执行。
- 使用 Trae 源代码管理面板提交 7 次有意义的本地提交，并核对工作区干净。
- 附 Trae 终端截图、源代码管理面板提交列表截图。

## 二、真实截图清单

已具备或可直接补拍：

1. 昵称登录页。
2. 聊天室首屏：最近 20 条、昵称、时间、在线人数。
3. 重复内容 429 提示与剩余秒数。
4. 两个浏览器窗口在线列表，以及其中一侧登出后的变化。
5. `/history` 第一页、连续第三页、末页“已到最早一页”。
6. `tests.acceptance_login` 的 3/3 输出。
7. `tests.acceptance_messages` 的 F3/F4/F5 与归档输出。
8. `tests.acceptance_history` 的 F6/F7 输出。
9. Redis 重建 `nickname_diff=0`、`hot_diff=0` 输出。
10. MySQL 故障时 `/history` 的 503 提示页。
11. 进程强杀“丢失 0 条、时间窗 2.47s”输出。
12. 性能验收的 10×10、P95 和落库时延输出。
13. 本机 `git log --oneline` 提交列表。
14. 最终推送后的 GitHub 提交列表截图（待推送后补拍）。
15. GitHub 仓库源码目录截图，显示 `src/`、`sql/`、`docs/`、`tests/`（待推送后补拍）。
16. GitHub 仓库首页，显示仓库名、可见性和最新提交（待推送后补拍）。

## 三、5 分钟答辩提纲

| 时间 | 内容 |
|---|---|
| 0:00–0:40 | 项目目标：Redis 聊天室；说明 Flask + Redis + MySQL 三层定位 |
| 0:40–1:30 | 双库分工：Redis 热数据与易失状态，MySQL 账号/消息/审计权威存储 |
| 1:30–2:10 | 登录、会话、在线状态与两套过期规则：会话 1800 秒，在线 600 秒 |
| 2:10–2:30 | 消息发送原子流程：Lua 去重、热窗口 200、待归档队列 |
| 2:30–4:10 | 三项现场演示（见下） |
| 4:10–4:40 | 故障恢复与性能数据：MySQL 降级、强杀 0 丢、P95 数据 |
| 4:40–5:00 | 问题与改进：持久化、监控、认证和分页筛选 |

### 演示前准备

1. 启动 Web：

```powershell
.\.venv\Scripts\python.exe -m src.app
```

2. 另开终端启动归档程序：

```powershell
.\.venv\Scripts\python.exe -m src.archiver
```

3. 确认 MySQL 和 Redis 正常；准备一个未使用的昵称登录。
4. 演示重复限流时使用一段此前未发送过的内容，避免 120 秒去重提前触发。

### 演示一：重复消息限流

- 操作：在聊天室输入同一内容，连续发送两次。
- 预期：第一次成功并跳回聊天室，第二次返回 429，页面提示“重复内容已被拒绝，请 N 秒后再试”。
- 对应函数：路由 `send_message`、服务 `ChatService.send`、Redis 方法 `RealtimeService.push_message`、Lua 脚本 `_SEND_MESSAGE_SCRIPT`。

### 演示二：历史分页查到移出 Redis 的消息

- 操作：打开 `/history`，连续点击“下一页（更早）”，找到一条早期消息（如 `HIST-...-000` 或更早的测试消息）。
- 预期：该消息已不在 `messages:hot` 的 200 条中，但历史页面能正常显示；末页出现“已到最早一页”。
- 对应函数：路由 `history`、服务 `ChatService.read_history`、持久层 `PersistentService.history_messages`。

### 演示三：Redis 重建后对账差异为 0

- 操作：使用隔离前缀和测试昵称模式执行：

```powershell
.\.venv\Scripts\python.exe -m src.rebuild_redis --prefix "redis_chatroom:demo_rebuild:" --nickname-pattern "test_rebuild_%"
```

- 预期：输出 `nickname_diff=0`、`hot_diff=0` 和 `REBUILD RESULT: PASSED (nickname_diff=0, hot_diff=0)`。
- 对应函数：`fetch_accounts`、`fetch_messages`、`main`（`src/rebuild_redis.py`）。

## 四、两道追问准备

### 追问一：为什么用 MySQL 做权威存储？

Redis 负责高频读写和短生命周期状态，但昵称唯一性、消息持久化和审计需要事务与唯一约束。MySQL 的 `accounts.nickname` 唯一索引是并发下的最终裁决，`messages.idempotency_key` 唯一索引保证重复归档被丢弃，审计也依赖事务写入。Redis 昵称集合和热窗口可以从 MySQL 重建，反向则无法从 Redis 恢复完整历史，因此 MySQL 必须是权威存储。

### 追问二：消息发送成功但尚未归档时发生故障会怎样？

发送请求在返回前已通过 Lua 原子写入 `messages:hot` 和 `messages:pending`，因此 Web 进程被强杀不会丢失消息；归档程序重启后先按原顺序恢复 `messages:processing` 中的在途消息，再用同一个幂等键写入 MySQL，唯一约束避免重复。实测停机 2 秒丢失 0 条，时间窗约 2.47 秒。需要说明的边界是：如果 Redis 自身数据丢失且消息尚未归档，这部分消息无法从 MySQL 恢复；当前通过 Redis 持久化配置规避，属于后续改进项。
