# 架构与数据架构说明

## 当前阶段结构

```text
浏览器表单/Cookie
      ↓
Flask 视图层（src/app.py，只负责请求、响应和页面提示）
      ↓
AuthService / ChatService（src/services.py）
      ├─ RealtimeService → RedisStorage → Redis（热消息、会话、在线、限流）
      └─ PersistentService → MySQLStorage → MySQL（账号、审计、消息归档）

后台归档程序（src/archiver.py）
      Redis messages:pending → MySQL messages（唯一幂等键）
```

视图层不创建或调用 Redis/MySQL 客户端。昵称占位、令牌签发与校验、消息写入、在线状态归实时服务；账号写入、审计、消息归档与回源查询归持久服务。

## MySQL 表与约束

数据库：`redis_chatroom`，存储引擎 InnoDB，字符集 utf8mb4。昵称使用 `utf8mb4_bin`，与 Redis 一样按精确字符区分。

| 表 | 必备字段 | 主键、约束与索引 |
|---|---|---|
| `accounts` | `nickname`、`created_at`、`last_login_at`、`status` | `id` 主键；`uq_accounts_nickname(nickname)` 唯一约束 |
| `messages` | `idempotency_key`、`nickname`、`content`、`sent_at` | `id` 主键；幂等键唯一；`sent_at` 索引；`(nickname, id)` 复合索引 |
| `audit_logs` | `nickname`、`action`、`source_ip`、`created_at` | `id` 主键；`(nickname, created_at)` 复合索引 |

两库使用昵称逻辑关联，不建跨库外键。消息表的 `idempotency_key` 与 Redis 消息体中的同一字段共用，防止重复归档。

## Redis key 清单

统一前缀：`redis_chatroom:`。

| key | 类型 | 用途 | 过期与恢复 | 状态 |
|---|---|---|---|---|
| `nicknames` | Set | 原子昵称占位 | 不过期；可从账号表重建 | 已实现 |
| `session:<token>` | String | Cookie 对应的登录态 | 1800 秒无操作过期；不可重建 | 已实现 |
| `messages:hot` | List | 最近 200 条热消息 | 裁剪控长；可从消息表重建 | 已实现 |
| `messages:pending` | List | 尚未归档的消息 | 不裁剪，归档后移除 | 已实现 |
| `messages:processing` | List | 归档中的在途消息 | 重启时按原顺序放回 pending | 已实现 |
| `online` | Set | 在线昵称集合 | 10 分钟无活动清理；易失状态 | 已实现 |
| `activity` | Hash | 昵称最近活跃时间 | 定时清理；易失状态 | 已实现 |
| `dedup:<nickname>:<sha256>` | String | 120 秒重复内容限制 | 120 秒；无需重建 | 已实现 |

## 登录数据流与失败分支

1. 视图层读取并提交昵称，服务层去除首尾空白并校验 1–32 字符。
2. Redis 使用单条 `SADD` 原子占位；返回 0 时明确提示昵称重复。
3. 占位成功后，MySQL 在同一事务中写入账号和登录审计；`uq_accounts_nickname` 是唯一性的最终裁决。
4. MySQL 返回重复键时拒绝登录并保留占位，使 Redis 与权威账号表一致。
5. MySQL 写库或审计失败时事务回滚，并执行 `SREM` 撤销本次 Redis 占位，避免失败请求永久占用昵称。
6. 成功后使用安全随机令牌，单条 `SET NX EX` 写入 Redis 会话；Cookie 只保存令牌，并设置 HttpOnly 与 SameSite=Lax。
7. 会话校验使用 Redis Lua 原子完成读取和 TTL 刷新，实现 30 分钟无操作过期；删除令牌后聊天室跳回登录页。

## 发送与归档数据流

1. 服务层校验消息非空且不超过 500 字。
2. 单条 Lua 脚本原子完成：检查并写入 120 秒去重键、`LPUSH` 热窗口并裁剪到 200 条、`LPUSH` 待归档队列、更新活跃时间。去重键已存在时返回剩余 TTL，接口以 429 提示。
3. 热窗口裁剪只影响展示；待归档队列独立保存每一条消息，因此尚未落库的消息不会因裁剪丢失。
4. 后台归档程序用 `RPOPLPUSH` 从待归档队列尾部取出最早消息，批量执行 `INSERT IGNORE`。MySQL 幂等键唯一约束保证重复归档被丢弃。
5. 归档成功后才从 `messages:processing` 移除；进程重启时按原顺序把在途消息放回待归档队列，再继续补写。
6. 读首屏时先读热窗口；热窗口为空才回源 MySQL 最近 200 条并回填，回填由 Redis 锁串行化，且热窗口非空时跳过回填。

## 在线状态与会话

- 进入聊天室、发送消息、心跳都会刷新 `activity` 并加入 `online`。
- 心跳、聊天室页面和在线列表读取时清理超过 600 秒无活动的成员。
- 主动登出删除在线状态、写入登出审计并撤销会话令牌。
- 在线超时（600 秒）与会话过期（1800 秒）相互独立：超时只影响在线列表，登录态仍由会话 TTL 决定。

## 历史分页数据流

1. 历史页从 Cookie 校验会话后，直接调用服务层查询 MySQL，不读 Redis 热窗口。
2. 查询按主键 `id DESC` 排序，首次请求不带游标，之后以当前页最小 `id` 作为 `before` 游标，条件为 `id < before`。
3. 每页取 21 条判断是否还有更早数据，返回 20 条；返回条数不足 20 或没有第 21 条时，页面显示“已到最早一页”。
4. 新消息写入后主键更大，不会进入更早游标的结果集，因此翻页期间新增消息不会造成重复或遗漏。
5. 消息表使用主键和 `(nickname, id)` 复合索引；历史查询不回填 Redis，避免把全量历史灌入内存。

## 故障分支与降级

| 故障 | 实际表现 | 仍可用功能 | 恢复方式 |
|---|---|---|---|
| MySQL 连接失败 | 登录返回 503 并回滚 Redis 昵称占位；历史页返回 503 并显示“MySQL 连接失败”提示 | 最近消息、发送消息、心跳、在线状态、会话校验、登出 | 恢复连接后归档程序补写待归档消息，对账差异为 0 |
| Redis 数据被清空 | 昵称集合和热窗口丢失，历史仍可从 MySQL 查询 | MySQL 历史数据完整 | 执行 `src.rebuild_redis` 从 MySQL 重建昵称集合和最近 200 条消息，`nickname_diff=0`、`hot_diff=0` |
| 归档进程中断 | 消息保留在 `messages:pending` 和 `messages:processing` | 发送、首屏、在线状态不受影响 | 重启归档程序，按原顺序恢复在途消息后补写；幂等键防止重复 |
| 发送进程被强杀 | 发送已写入 Redis 后进程退出，消息尚未归档 | 重启后的 Web 和归档程序仍可读取该消息 | 归档程序重启后补写；实测停机 2 秒丢失 0 条，时间窗约 2.47 秒 |

MySQL 故障验收使用 `MYSQL_PORT=3307` 的独立配置对象模拟本项目连接失败，不修改全局配置；Redis 重建验收使用独立测试前缀和昵称模式，只操作测试范围内键。

## Redis 重建与丢失边界

- 可重建：`nicknames` 从账号表全量重建；`messages:hot` 从消息表最近 200 条重建。
- 丢失后需重新登录：`session:<token>`。
- 丢失后需重新积累：`online`、`activity`、`dedup:<nickname>:<sha256>`。
- 重建脚本先删除目标前缀的昵称集合和热窗口，再写入重建结果，并输出昵称差异与热窗口差异；两项均为 0 才判定通过。

## 六条数据路径范围

- 登录：已实现并验收，含昵称占位、唯一约束裁决、失败回滚和 30 分钟滑动会话。
- 发送消息：已实现，包含原子重复判定、热窗口写入与裁剪、待归档队列和异步归档。
- 读取热消息：已实现，空窗口时仅回源最近 200 条，回填有锁保护。
- 历史分页：已实现，直接查询 MySQL，每页 20 条，主键游标稳定翻页，并验证翻页期间新增消息不破坏结果。
- 在线用户与登出：已实现，包含在线集合、活跃时间、心跳、登出审计和 600 秒超时清理。
- 故障分支：已实现并验收 MySQL 连接失败降级、Redis 隔离重建、归档进程中断恢复和发送进程强杀恢复；幂等键保证归档不重复。
