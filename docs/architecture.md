# 架构与数据架构说明

## 当前阶段结构

```text
浏览器表单/Cookie
      ↓
Flask 视图层（src/app.py，只负责请求、响应和页面提示）
      ↓
AuthService（src/services.py）
      ├─ RealtimeService → RedisStorage → Redis
      └─ PersistentService → MySQLStorage → MySQL
```

视图层不创建或调用 Redis/MySQL 客户端。昵称占位、令牌签发与校验归实时服务；账号写入和登录审计归持久服务。

## MySQL 表与约束

数据库：`redis_chatroom`，存储引擎 InnoDB，字符集 utf8mb4。昵称使用 `utf8mb4_bin`，与 Redis 一样按精确字符区分。

| 表 | 必备字段 | 主键、约束与索引 |
|---|---|---|
| `accounts` | `nickname`、`created_at`、`last_login_at`、`status` | `id` 主键；`uq_accounts_nickname(nickname)` 唯一约束 |
| `messages` | `idempotency_key`、`nickname`、`content`、`sent_at` | `id` 主键；幂等键唯一；`sent_at` 索引；`(nickname, id)` 复合索引 |
| `audit_logs` | `nickname`、`action`、`source_ip`、`created_at` | `id` 主键；`(nickname, created_at)` 复合索引 |

两库使用昵称逻辑关联，不建跨库外键。消息归档与历史分页表结构已建立，功能在后续阶段实现。

## Redis key 清单

统一前缀：`redis_chatroom:`。

| key | 类型 | 用途 | 过期与恢复 | 当前状态 |
|---|---|---|---|---|
| `nicknames` | Set | 原子昵称占位 | 不过期；可从账号表重建 | 已实现 |
| `session:<token>` | String | Cookie 对应的登录态 | 1800 秒无操作过期；不可重建 | 已实现 |
| `messages:hot` | List | 最近 200 条热消息 | 裁剪控长；可从消息表重建 | 后续阶段 |
| `online` | Set | 在线昵称集合 | 定时清理；易失状态 | 后续阶段 |
| `activity` | Hash | 昵称最近活跃时间 | 定时清理；易失状态 | 后续阶段 |
| `dedup:<nickname>:<hash>` | String | 120 秒重复内容限制 | 120 秒；无需重建 | 后续阶段 |

## 登录数据流与失败分支

1. 视图层读取并提交昵称，服务层去除首尾空白并校验 1–32 字符。
2. Redis 使用单条 `SADD` 原子占位；返回 0 时明确提示昵称重复。
3. 占位成功后，MySQL 在同一事务中写入账号和登录审计；`uq_accounts_nickname` 是唯一性的最终裁决。
4. MySQL 返回重复键时拒绝登录并保留占位，使 Redis 与权威账号表一致。
5. MySQL 写库或审计失败时事务回滚，并执行 `SREM` 撤销本次 Redis 占位，避免失败请求永久占用昵称。
6. 成功后使用安全随机令牌，单条 `SET NX EX` 写入 Redis 会话；Cookie 只保存令牌，并设置 HttpOnly 与 SameSite=Lax。
7. 会话校验使用 Redis Lua 原子完成读取和 TTL 刷新，实现 30 分钟无操作过期；删除令牌后聊天室跳回登录页。

## 六条数据路径范围

- 登录：本轮实现并验收，流程如上。
- 发送消息：后续经实时服务完成重复内容判定、热窗口写入与裁剪，再异步归档 MySQL。
- 读取热消息：后续先读 Redis，空窗口时仅从 MySQL 回源最近 200 条。
- 历史分页：后续直接查询 MySQL，使用 `(nickname, id)` 与主键游标，避免把全量历史灌入 Redis。
- 在线用户与登出：后续使用在线集合、活跃时间映射和会话清理。
- 故障分支：MySQL 失败时本轮登录回滚占位并提示；Redis 数据丢失时昵称集合可由账号表重建，会话需重新登录。
