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
