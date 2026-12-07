# 用 Redis 开发一个聊天室网站

课程实训项目一。当前阶段完成 Git 配置、MySQL/Redis 初始化、昵称登录、Cookie 会话和三项登录验收；发消息、限流、历史分页与 GitHub 推送留到后续阶段。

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

```powershell
.\.venv\Scripts\python.exe -m src.app
```

访问 `http://127.0.0.1:5000/login`。

## 本轮验收

```powershell
.\.venv\Scripts\python.exe -m tests.acceptance_login
```

脚本使用真实 MySQL 和 Redis，依次验证：

1. 正常昵称进入聊天室，Cookie 会话 TTL 不超过 1800 秒；
2. 同一昵称 10 线程并发登录，仅 1 次返回 303，其余 9 次返回 409，账号表该昵称仅 1 行；
3. 删除 Redis 会话令牌后，访问 `/chatroom` 返回 302 并跳转 `/login`。

测试昵称以 `test_normal_` 和 `test_race_` 开头，每次运行生成独立测试数据，便于核对和截图。
