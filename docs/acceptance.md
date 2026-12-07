# 昵称登录阶段验收记录

- 验收日期：2026-12-07
- 环境：Windows、Python 3.13.1、Flask 2.3.3、MySQL 8.0.44、Redis 5.0.14.1
- 数据库：`redis_chatroom`；Redis 前缀：`redis_chatroom:`

## 双库初始化

实际执行：

```powershell
.\.venv\Scripts\python.exe -m src.init_db
```

真实结果：

```text
MySQL 初始化通过：database=redis_chatroom, tables=accounts, audit_logs, messages
Redis 初始化通过：PING=True, key_prefix=redis_chatroom:
```

已通过 `information_schema.STATISTICS` 核对：账号昵称唯一索引、消息幂等键唯一索引、消息时间索引、消息 `(nickname, id)` 复合索引、审计 `(nickname, created_at)` 复合索引均存在。

## 三项功能验收

实际执行：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_login
```

最终真实输出：

```text
[PASS] 正常昵称登录：HTTP 200，nickname=test_normal_2df745aa，session_ttl=1800s，chatroom=已显示昵称
[PASS] 同一昵称 10 路并发：success=1，duplicate=9，mysql_account_rows=1，nickname=test_race_32aed28f，statuses=[303, 409, 409, 409, 409, 409, 409, 409, 409, 409]
[PASS] 删除会话令牌：deleted_keys=1，GET /chatroom=302，Location=/login
ACCEPTANCE RESULT: 3/3 PASSED
```

独立查询 MySQL 的交叉核对结果：

```text
Account rows: (('test_normal_2df745aa', 1), ('test_race_32aed28f', 1))
Login audit rows: (('test_normal_2df745aa', 1), ('test_race_32aed28f', 1))
```

另用模拟 MySQL 写库异常配合真实 Redis 验证失败分支，结果为：

```text
[PASS] MySQL 写库失败后 Redis 占位已回滚：nickname=test_rollback_9f9c1759，exists=False
```

## 结果对照

| 验收项 | 真实结果 | 状态 |
|---|---|---|
| 正常昵称进入聊天室 | HTTP 200，页面显示 `test_normal_2df745aa`，Redis TTL 为 1800 秒 | 通过 |
| 同一昵称并发登录 10 次 | 1 个 303、9 个 409；`test_race_32aed28f` 在账号表仅 1 行 | 通过 |
| 删除会话令牌后访问聊天室 | 删除 1 个 Redis 键；响应 302，`Location=/login` | 通过 |
| 占位成功但 MySQL 写库失败 | 登录失败且 Redis 占位被撤销，无残留昵称 | 通过 |

## 适合截入实训报告的位置

1. **双库初始化证据**：Trae 终端中 `src.init_db` 的两行成功输出，以及 `information_schema.STATISTICS` 的索引查询结果。
2. **核心验收证据**：Trae 终端中 `tests.acceptance_login` 的三条 `[PASS]` 和末尾 `ACCEPTANCE RESULT: 3/3 PASSED`，建议放在“测试与结果”章节。
3. **页面证据**：启动网站后，分别截取昵称登录页和显示新昵称的“聊天室占位页”。验收脚本已删除 `test_normal_2df745aa` 的会话，页面截图应使用一个新的未占用昵称。
4. **数据库证据**：截图上述 `Account rows` 与 `Login audit rows` 查询结果，证明并发昵称只有一行且成功登录写入审计。
5. **Git 过程证据**：首次提交后，截取 Trae 源代码管理面板中的提交记录和提交说明。

## 问题与修复记录

首次执行验收时，PyMySQL 1.2.4 的连接上下文管理器只关闭连接、不提交事务，尾部重复关闭又触发 `Already closed`。已将账号与审计写入改为显式 `commit()`、异常 `rollback()` 和连接状态检查，清理失败测试遗留的 `test_normal_aee31734` Redis 占位后重新执行，最终三项全部通过。

# 第二阶段验收记录：F3、F4、F5 与异步归档

- 验收日期：2026-12-07
- 环境：Windows、Python 3.13.1、Flask 2.3.3、MySQL 8.0.44、Redis 5.0.14.1
- 数据库：`redis_chatroom`；Redis 前缀：`redis_chatroom:`
- 端口检查：开始前 `Get-NetTCPConnection -LocalPort 5000` 返回空闲，未发现旧 Flask 实例；本轮验收和后续启动均使用当前仓库代码。

## 实际执行命令

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_messages
```

脚本启动真实 `src.archiver` 子进程，使用真实 MySQL 与 Redis，并自动重跑第一阶段 3 项验收。

## 真实输出

```text
[PASS] 消息落库时延：0.35s（要求不超过 3 秒）
[PASS] F3 首屏：渲染 20 条，含昵称、内容、发送时间；最新消息 F3-3985a055-29 可见，最早 F3-3985a055-00 不在首屏
[PASS] F4 长度边界：500 字接受（303），501 字拒绝（400）
[PASS] F4 重复发送：第二次 429，提示剩余 120 秒，MySQL 仅 1 条
[PASS] F4 原子重复判定：10 路并发相同内容仅 1 次 303，9 次 429，状态=[303, 429, 429, 429, 429, 429, 429, 429, 429, 429]
[PASS] F5 在线状态：心跳返回在线人数 2，包含 test_msg_a_3985a055 与 test_msg_b_3985a055
[PASS] F5 主动登出：test_msg_b_3985a055 离线，会话令牌删除，在线列表已移除
[PASS] F5 超时与会话分离：10 分钟无活动后 test_msg_a_3985a055 离线，但会话 TTL 仍为 1800s；删除令牌后访问聊天室返回 302 /login
[PASS] F7 热窗口上限：发送 210 条后热窗口长度=200，待归档=210；未归档消息未因裁剪丢失，MySQL 仍为 0 条
[INFO] 已模拟归档进程中断：1 条消息滞留在 processing 列表
[PASS] 归档重启补写：停止归档期间积压 210 条，重启后全部写入 MySQL，含 1 条在途消息恢复
[PASS] 归档完整性：test_msg_a_3985a055=34 条，test_msg_c_3985a055=210 条，全库幂等键 488 个且无重复，热窗口保持 200 条
[PASS] 热窗口回源：清空后从 MySQL 回填最近 200 条，当前长度=200，首屏仍为 20 条
[PASS] 正常昵称登录：HTTP 200，nickname=test_normal_30eb9ea2，session_ttl=1800s，chatroom=已显示昵称
[PASS] 同一昵称 10 路并发：success=1，duplicate=9，mysql_account_rows=1，nickname=test_race_7ee409a2，statuses=[303, 409, 409, 409, 409, 409, 409, 409, 409, 409]
[PASS] 删除会话令牌：deleted_keys=1，GET /chatroom=302，Location=/login
ACCEPTANCE RESULT: 3/3 PASSED
[PASS] 第一阶段回归：登录、并发唯一、会话删除 3/3 仍然通过
ACCEPTANCE RESULT: F3/F4/F5 + 归档全部通过
```

## 结果对照

| 验收项 | 真实结果 | 状态 |
|---|---|---|
| F3 最近 20 条首屏 | 页面渲染 20 条，含昵称、内容、发送时间；30 条中最新的 20 条可见，最早 10 条不在首屏 | 通过 |
| F4 500/501 字边界 | 500 字返回 303，501 字返回 400 并提示上限 | 通过 |
| F4 重复内容与剩余秒数 | 第二次发送返回 429，提示剩余 120 秒，MySQL 仅 1 条 | 通过 |
| F4 原子重复判定 | 10 路并发相同内容仅 1 次 303、9 次 429 | 通过 |
| F5 在线人数与昵称列表 | 心跳返回在线人数 2，包含两个测试昵称 | 通过 |
| F5 主动登出 | 登出后在线集合移除、会话令牌删除、心跳列表不再包含该昵称 | 通过 |
| F5 超时清理与会话分离 | 600 秒无活动后离线，但会话 TTL 仍为 1800 秒；删除令牌后访问聊天室 302 跳转登录页 | 通过 |
| F7 热窗口上限 | 发送 210 条后热窗口长度精确为 200，待归档 210 条，MySQL 仍为 0 条 | 通过 |
| 未归档消息不丢失 | 热窗口裁剪后，210 条消息全部保留在待归档队列并在重启后归档 | 通过 |
| 归档重启补写 | 停止归档期间积压 210 条，模拟 1 条在途消息，重启后全部写入 MySQL | 通过 |
| 3 秒内落库 | 发送到 MySQL 可查耗时 0.35 秒 | 通过 |
| 归档完整性 | 测试昵称 A 34 条、C 210 条；全库 488 个幂等键无重复 | 通过 |
| 热窗口为空回源 | 清空后从 MySQL 回填 200 条，首屏仍为 20 条 | 通过 |
| 第一阶段回归 | 登录、并发唯一、会话删除 3/3 通过 | 通过 |

## 适合截入实训报告的位置

1. **F3 首屏截图**：启动 Web 和归档程序后，用新昵称登录，截取展示最近消息、昵称、发送时间和在线人数的聊天室页面。
2. **F3/F4/F5 验收总输出**：Trae 终端中 `tests.acceptance_messages` 的全部 `[PASS]` 行和末尾 `ACCEPTANCE RESULT: F3/F4/F5 + 归档全部通过`，建议放在“测试与结果”章节。
3. **F4 重复提示截图**：在同一窗口连续发送相同内容两次，截取“重复内容已被拒绝，请 N 秒后再试”的页面提示和 HTTP 429 结果。
4. **F5 双窗口截图**：两个浏览器窗口分别登录不同昵称，截取两边在线人数与昵称列表；其中一个窗口登出后再截一次，显示该昵称从在线列表消失。
5. **归档证据**：截取归档程序终端输出（启动、批量归档）以及 MySQL 中 `SELECT COUNT(*), COUNT(DISTINCT idempotency_key) FROM messages` 的结果，证明归档完整且幂等键无重复。
6. **Redis 证据**：截取 `LLEN redis_chatroom:messages:hot` 为 200、`LLEN redis_chatroom:messages:pending` 在归档前后的变化。
7. **Git 过程证据**：截取 Trae 源代码管理面板中本轮提交记录及提交说明。

## 问题与修复记录

首次运行第二阶段验收时，归档程序恢复在途消息使用了 `RPOPLPUSH processing pending`，会把中断消息放到待归档队列头部，导致恢复后归档顺序与发送顺序不一致，热窗口回填首屏校验失败。已改为使用 Lua 脚本原子执行 `LPOP processing` 加 `RPUSH pending`，按原顺序把在途消息放回队尾；重新执行后归档顺序、完整性和回填全部通过。
