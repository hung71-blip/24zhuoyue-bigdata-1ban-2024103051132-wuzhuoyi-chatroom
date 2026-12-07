# V2 迭代记录：异步归档可靠性

## 基线

- V1 基线提交：`0078de881b7520782bcd35e9f2e870491062e22a`
- 本轮范围：只处理 Redis 到 MySQL 的异步归档可靠性，不改变登录、发送、在线、历史分页和前端行为。
- 隔离方式：每个测试场景使用独立 MySQL 库 `redis_chatroom_crash_<run_id>` 和独立 Redis 前缀 `redis_chatroom:crash_<scenario>_<run_id>:`，结束后删除库并清理前缀键。

## 代码阅读结论

- 归档批次先用 `RPOPLPUSH pending processing` 移入在途队列，再执行批量 `INSERT IGNORE` 并提交 MySQL。
- 成功后用 `LREM processing 1 item` 逐条确认。
- 程序启动时执行 Lua 脚本 `LPOP processing` + `RPUSH pending`，按原顺序恢复在途消息。
- MySQL `messages.idempotency_key` 唯一约束保证重复归档不会产生重复行。
- V1 已覆盖“归档重启后补写积压”，但没有单独覆盖“在途未提交”和“已提交未确认”两个中断点，也没有归档状态指标。

## 修改前基线结果

执行命令：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_archive_crash
```

真实输出：

```text
[PASS] before_commit: before_mysql_rows=0, after_mysql_rows=20, unique_keys=20, pending=0, processing=0, stats=MISSING
[PASS] after_commit: before_mysql_rows=20, after_mysql_rows=20, unique_keys=20, pending=0, processing=0, stats=MISSING
BASELINE RESULT: 2/2 DATA PASSED, STATS NOT AVAILABLE
```

结论：现有恢复逻辑在两组中断点下均正确，消息总数和唯一幂等键数均为 20，待处理和在途队列均清空；唯一缺口是 Redis 中没有归档状态。

### 基线测试中的一次测试数据修正

首次基线运行时，`before_commit` 场景昵称为 `test_crash_before_commit_<run_id>`，长度 33 字符，超过 MySQL `nickname VARCHAR(32)`。`INSERT IGNORE` 将超长值截断后写入，导致按完整昵称查询为 0。将测试昵称改为 `test_crash_b_<run_id>` 后基线通过。该问题属于测试数据构造错误，正常登录流程有 1–32 字符校验，不会产生超长昵称；本轮不修改归档逻辑，仅记录该边界。

## 两个中断点的模拟方式

| 中断点 | 模拟状态 | 重启后预期 |
|---|---|---|
| 已转入在途，MySQL 未提交 | `messages:processing` 有 20 条，MySQL 0 条 | 恢复回待处理队列，重新归档为 20 条，唯一键 20 |
| MySQL 已提交，Redis 未确认 | MySQL 已有 20 条，`messages:processing` 仍有同样 20 条 | 恢复回待处理队列，重复归档被唯一键忽略，最终仍为 20 条 |

## 本轮改动

只增加可观测状态，不改变恢复和提交逻辑：

- 新增 Redis Hash `archive:stats`，随项目前缀隔离。
- 字段：
  - `inserted_total`：实际新插入 MySQL 的行数。
  - `processed_total`：成功处理并从在途队列确认的消息数。
  - `archived_total`：成功确认的归档总数，与 `processed_total` 同口径。
  - `recovered_total`：从在途队列恢复到待处理队列的消息数。
  - `failed_total`：归档批次或清理失败的次数。
  - `pending_depth`：当前待处理积压量。
  - `processing_depth`：当前在途量。
  - `started_at`、`updated_at`：进程启动和状态更新时间。
  - `last_error`：最近一次失败原因。
- 状态写入失败只打印警告，不影响归档主流程。
- 新增 `python -m src.archiver --stats`，直接读取并打印当前归档状态。
- 正常批次日志增加累计入库数、累计确认数和积压量。

## 修改后结果

执行同一脚本并启用状态断言：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_archive_crash --require-stats
```

真实输出：

```text
[PASS] before_commit: before_mysql_rows=0, after_mysql_rows=20, unique_keys=20, pending=0, processing=0, stats={'started_at': '1796614038', 'recovered_total': '20', 'inserted_total': '20', 'processed_total': '20', 'archived_total': '20', 'failed_total': '0', 'pending_depth': '0', 'processing_depth': '0', 'updated_at': '1796614038'}
[PASS] after_commit: before_mysql_rows=20, after_mysql_rows=20, unique_keys=20, pending=0, processing=0, stats={'started_at': '1796614039', 'recovered_total': '20', 'inserted_total': '0', 'processed_total': '20', 'archived_total': '20', 'failed_total': '0', 'pending_depth': '0', 'processing_depth': '0', 'updated_at': '1796614039'}
V2 RESULT: 2/2 PASSED, STATS VERIFIED
```

差异说明：

- 数据层结果与修改前完全一致：两组均为 20 条、20 个唯一幂等键、两个队列为 0。
- `before_commit` 的 `inserted_total=20`，`after_commit` 的 `inserted_total=0`，准确反映第二次是重复归档被唯一键忽略。
- 两组 `recovered_total=20`、`processed_total=20`、`archived_total=20`、`failed_total=0`。
- 修改前 `archive:stats` 不存在；修改后可查询完整状态。

实际状态查询：

```powershell
$env:REDIS_PREFIX='redis_chatroom:'
.\.venv\Scripts\python.exe -m src.archiver --stats
```

主前缀实测输出：

```json
{
  "archived_total": "549",
  "failed_total": "0",
  "inserted_total": "549",
  "pending_depth": "0",
  "processed_total": "549",
  "processing_depth": "0",
  "recovered_total": "1",
  "started_at": "1796614051",
  "updated_at": "1796614055"
}
```

## F1–F7 回归

执行命令：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_login
.\.venv\Scripts\python.exe -m tests.acceptance_messages
.\.venv\Scripts\python.exe -m tests.acceptance_history
```

真实结果摘要：

```text
ACCEPTANCE RESULT: 3/3 PASSED
ACCEPTANCE RESULT: F3/F4/F5 + 归档全部通过
[PASS] 第一阶段回归：登录、并发唯一、会话删除 3/3 仍然通过
[PASS] F7 对账：本批发送 300 条，MySQL 入库 300 条，差异 0
[PASS] F6 最早页：共 81 页/1609 条，无重无漏，末页提示“已到最早一页”
ACCEPTANCE RESULT: F6/F7 历史分页与容量全部通过
```

| 范围 | 结果 |
|---|---|
| F1/F2 登录、并发唯一、会话删除 | 3/3 通过 |
| F3 最近消息首屏 | 通过 |
| F4 长度边界、重复限流、并发原子判定 | 通过 |
| F5 在线、登出、超时与会话分离 | 通过 |
| F6 历史分页、游标稳定、最早页 | 通过 |
| F7 热窗口、容量、归档对账 | 通过 |

## 测试范围与真实差异

- 测试范围仅覆盖归档进程的两个中断点和状态指标；未修改发送、认证、在线和历史查询。
- 修改前后数据结果一致，没有消息丢失、重复或顺序变化。
- 本轮没有复现需要修复的归档逻辑缺陷，保留原有恢复算法。
- 新增状态指标属于运维可观测性，不改变消息处理语义。

## 适合截图的位置

1. 终端中 `BASELINE RESULT: 2/2 DATA PASSED, STATS NOT AVAILABLE` 与两条 `[PASS]`，用于证明修改前基线。
2. 终端中 `--require-stats` 的两条 `[PASS]` 和 `V2 RESULT: 2/2 PASSED, STATS VERIFIED`。
3. Redis 中 `HGETALL redis_chatroom:archive:stats` 的结果，或 `python -m src.archiver --stats` 的 JSON 输出。
4. F1–F7 三组回归的末尾 `ACCEPTANCE RESULT` 行。
5. `git log` 中 V2 独立提交记录。

# V3 迭代记录：实时刷新与断线补拉

## 版本差异

| 版本 | 提交 | 主要变化 | 实时刷新 |
|---|---|---|---|
| V1 | `0078de8` | 完成 F1–F7、异步归档、重建、降级和性能验收 | 无，需要手动刷新 |
| V2 | `1dbcbc4` | 增加归档状态指标 `archive:stats` 和两个归档中断点回归 | 无，Web 行为未变 |
| V3 | 本轮提交 | 增加 SSE 实时推送、断线补拉、输入保留和前端去重 | 有 |

## V2 修改前实际表现

使用 Playwright 启动两个独立 Chrome 上下文 A/B，分别登录不同昵称。B 输入草稿后，A 发送一条消息，B 不刷新等待 3 秒。

真实输出：

```text
V2_BASELINE auto_visible=false
V2_BASELINE wait_seconds=3.0 observed_elapsed=3.07
V2_BASELINE draft_preserved_without_refresh=true
V2_BASELINE manual_reload_visible=true
V2_BASELINE draft_after_reload=''
V2_BASELINE duplicate_count=1
V2_BASELINE note=no automatic delivery; manual refresh required
```

结论：V2 不会自动把 A 的消息推送给 B；B 等待 3 秒仍不可见，手动刷新后才看到，同时正在输入的草稿被清空。

截图：

- `dist/v3-evidence/v2-b-before-send.png`
- `dist/v3-evidence/v2-b-after-3s-no-refresh.png`
- `dist/v3-evidence/v2-b-after-manual-refresh.png`

## V3 实现方式

- 新增 SSE 路由 `/stream`，连接时携带 `last_event_id` 或浏览器自动发送的 `Last-Event-ID`。
- 服务端每 0.5 秒读取热窗口，按幂等键找到客户端最后看到的消息，只推送其后的消息；如果游标已被热窗口裁剪，则补发最近 50 条，由客户端去重。
- 前端按 `idempotency_key` 维护 `seenKeys`，只追加新消息，不替换消息列表，因此 B 正在输入的 textarea 内容不受影响。
- 连续消息不会重复：服务端按游标推进，客户端再次按幂等键去重。
- 连接状态显示“实时连接已建立”或“连接中断，正在重连”，心跳逻辑保持不变。
- 提供 `window.chatRealtime.close()` 和 `window.chatRealtime.reconnect()`，用于验证断线重连和补拉；正常浏览器断线时 EventSource 会自动重连。
- 服务层新增 `read_recent_desc` 和 `read_since`，不改变原有发送、热窗口和归档逻辑。

## V3 浏览器实测

真实输出：

```text
V3 auto_visible=true
V3 arrival_latency_ms=357.31
V3 draft_preserved=true
V3 duplicate_counts=[1, 1, 1]
V3 status_after_close='连接已断开，等待重连…'
V3 missing_while_disconnected=true
V3 reconnect_catchup=true
V3 recovery_ms=8.07
V3 draft_preserved_after_recovery=true
V3 note=disconnect simulated by closing the SSE connection for 3 seconds
```

| 验收项 | 实测结果 |
|---|---|
| A 发送，B 不刷新可见 | 可见，到达延迟 357.31ms |
| B 正在输入的文字 | 实时消息到达后仍保留，断线恢复后仍保留 |
| 连续消息不重复 | 三条消息计数均为 1 |
| 断线期间消息不可见 | 关闭 SSE 连接后发送的第 3 条消息未到达 |
| 重连补拉 | 重连后 8.07ms 内补上第 3 条消息 |
| 补拉后去重 | 三条消息仍各 1 条 |

测量口径：

- 到达延迟从 A 点击发送开始，到 B 的 DOM 中出现该消息为止，包含 A 的完整表单 POST、303 跳转、服务端 0.5 秒推送周期和浏览器渲染。
- 断线通过 `window.chatRealtime.close()` 主动关闭 SSE 连接约 3 秒模拟，不是关闭操作系统网络；重连由 `window.chatRealtime.reconnect()` 触发，连接时携带最后一条消息的幂等键。
- 恢复时延从调用 `reconnect()` 开始，到 B 的 DOM 中出现漏掉的消息为止。

截图：

- `dist/v3-evidence/v3-b-before-send.png`
- `dist/v3-evidence/v3-b-realtime-msg1.png`
- `dist/v3-evidence/v3-b-two-messages.png`
- `dist/v3-evidence/v3-b-disconnected.png`
- `dist/v3-evidence/v3-b-recovered.png`

## 真实 HTTP 发送 P95

执行命令：

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_realtime
```

真实输出：

```text
[PASS] 真实 HTTP SSE 补拉：last_event_id 之后的消息成功补发
[PASS] 真实 HTTP 发送 P95：样本=200，P95=2.36ms，最大=38.03ms，最小=1.48ms
MEASUREMENT: 顺序 200 次 POST http://127.0.0.1:5000/messages，单个 keep-alive 连接，含 Werkzeug 处理与 Cookie 校验，不含浏览器渲染
ACCEPTANCE RESULT: V3 实时补拉与真实 HTTP P95 通过
```

测量口径与 V1/V2 的性能数据不同：本轮是本机真实 TCP HTTP 请求，顺序 200 次，单个 keep-alive 连接，包含 Flask 开发服务器和 Cookie 会话校验，不包含浏览器渲染；V1 的 0.72ms/0.68ms 是 Flask test client 进程内测量，两者不能直接横向比较。

## F1–F7 与 V2 归档回归

真实结果：

```text
ACCEPTANCE RESULT: 3/3 PASSED
ACCEPTANCE RESULT: F3/F4/F5 + 归档全部通过
[PASS] 第一阶段回归：登录、并发唯一、会话删除 3/3 仍然通过
[PASS] F6 最早页：共 134 页/2669 条，无重无漏，末页提示“已到最早一页”
ACCEPTANCE RESULT: F6/F7 历史分页与容量全部通过
V2 RESULT: 2/2 PASSED, STATS VERIFIED
```

回归过程中，`acceptance_history.py` 的页数保护阈值原为 100；累计测试数据已超过 2000 条，实际需要 134 页，因此将保护阈值调整为 500。该修改只影响测试保护条件，不涉及产品逻辑。

## V3 测试命令

```powershell
# 需先启动 Web 和归档程序
.\.venv\Scripts\python.exe -m src.app
.\.venv\Scripts\python.exe -m src.archiver

.\.venv\Scripts\python.exe -m tests.acceptance_realtime
.\.venv\Scripts\python.exe -m tests.acceptance_login
.\.venv\Scripts\python.exe -m tests.acceptance_messages
.\.venv\Scripts\python.exe -m tests.acceptance_history
.\.venv\Scripts\python.exe -m tests.acceptance_archive_crash --require-stats
```

浏览器证据脚本位于 `dist/v3-evidence/browser_v2_baseline.py` 和 `dist/v3-evidence/browser_v3_realtime.py`，使用本机 Chrome 和 Playwright，未加入项目运行依赖。

## 适合截图的位置

1. V2 基线：B 不刷新 3 秒仍看不到消息，以及手动刷新后看到消息但草稿为空。
2. V3 实时：A 发送后 B 的页面直接出现消息，输入框中草稿仍在。
3. V3 断线：B 显示“连接已断开，等待重连…”，第 3 条消息不在页面。
4. V3 恢复：重连后第 3 条消息出现，三条消息各 1 条。
5. 终端中 `V3 arrival_latency_ms=357.31`、`V3 recovery_ms=8.07`、`duplicate_counts=[1, 1, 1]`。
6. 终端中真实 HTTP P95 输出和 `MEASUREMENT` 口径说明。
7. F1–F7 与 `V2 RESULT: 2/2 PASSED, STATS VERIFIED` 回归输出。
8. V3 独立提交记录。
