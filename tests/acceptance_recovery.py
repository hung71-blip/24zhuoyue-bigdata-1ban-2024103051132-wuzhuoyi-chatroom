import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pymysql
import redis

from src.app import create_app
from src.config import Config
from tests.support import (
    check,
    login,
    mysql_connection,
    mysql_scalar,
    redis_client,
    start_archiver,
    stop_archiver,
    wait_until,
)

ROOT_DIR = Path(__file__).resolve().parent.parent


class BrokenMySQLConfig(Config):
    MYSQL_PORT = 3307


def fetch_rows(sql, args):
    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()
    finally:
        connection.close()


def part_rebuild(run_id):
    client, _ = redis_client()
    prefix = f"{Config.REDIS_PREFIX}rebuild_{run_id}:"
    nickname_pattern = f"test\\_rebuild\\_{run_id}\\_%"
    nicknames = [
        f"test_rebuild_{run_id}_a",
        f"test_rebuild_{run_id}_b",
        f"test_rebuild_{run_id}_c",
    ]

    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO accounts (nickname, status) VALUES (%s, 'active')",
                [(nickname,) for nickname in nicknames],
            )
            now = datetime.now()
            cursor.executemany(
                "INSERT INTO messages "
                "(idempotency_key, nickname, content, sent_at) "
                "VALUES (%s, %s, %s, %s)",
                [
                    (
                        str(uuid.uuid4()),
                        nicknames[index % len(nicknames)],
                        f"RB-{run_id}-{index:03d}",
                        now + timedelta(milliseconds=index),
                    )
                    for index in range(250)
                ],
            )
        connection.commit()
    finally:
        connection.close()

    for key in client.scan_iter(f"{prefix}*"):
        client.delete(key)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.rebuild_redis",
            "--prefix",
            prefix,
            "--nickname-pattern",
            nickname_pattern,
        ],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    print(result.stdout.strip())
    check(result.returncode == 0, f"重建脚本失败：{result.stderr}")
    check("nickname_diff=0" in result.stdout, "昵称差异不为 0")
    check("hot_diff=0" in result.stdout, "热窗口差异不为 0")

    check(client.scard(f"{prefix}nicknames") == 3, "重建昵称集合数量不正确")
    check(
        client.llen(f"{prefix}messages:hot") == Config.MESSAGE_HOT_WINDOW,
        "重建热窗口数量不正确",
    )
    expected = [
        row[0]
        for row in fetch_rows(
            "SELECT idempotency_key FROM messages "
            "WHERE nickname LIKE %s ORDER BY id DESC LIMIT %s",
            (nickname_pattern, Config.MESSAGE_HOT_WINDOW),
        )
    ]
    actual = [
        json.loads(item)["idempotency_key"]
        for item in client.lrange(f"{prefix}messages:hot", 0, -1)
    ]
    check(expected == actual, "重建热窗口与 MySQL 顺序不一致")
    print(
        f"[PASS] Redis 重建：独立前缀 {prefix}，昵称差异=0，"
        f"最近 {len(actual)} 条消息差异=0"
    )

    for key in client.scan_iter(f"{prefix}*"):
        client.delete(key)
    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM messages WHERE nickname LIKE %s", (nickname_pattern,)
            )
            cursor.execute(
                "DELETE FROM accounts WHERE nickname LIKE %s", (nickname_pattern,)
            )
        connection.commit()
    finally:
        connection.close()


def part_outage(app, normal_client, token, run_id):
    _, prefix = redis_client()
    pending_key = f"{prefix}messages:pending"
    client, _ = redis_client()
    normal_client.get("/chatroom")

    broken_app = create_app(BrokenMySQLConfig)
    broken = broken_app.test_client()
    broken.set_cookie(Config.SESSION_COOKIE_NAME, token)

    chatroom = broken.get("/chatroom")
    check(chatroom.status_code == 200, "MySQL 故障时最近消息页面应可用")
    check("最近消息" in chatroom.get_data(as_text=True), "故障页缺少最近消息")

    content = f"OUTAGE-{run_id}"
    response = broken.post("/messages", data={"content": content})
    check(response.status_code == 303, "MySQL 故障时发送应继续可用")
    check(
        mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
            (f"test_recover_{run_id}", content),
        )
        == 0,
        "MySQL 故障期间消息不应入库",
    )
    check(client.llen(pending_key) >= 1, "MySQL 故障期间待归档队列未保留消息")

    history = broken.get("/history")
    check(history.status_code == 503, "MySQL 故障时历史页应返回 503")
    check(
        "MySQL" in history.get_data(as_text=True),
        "历史页缺少 MySQL 故障提示",
    )

    heartbeat = broken.post("/heartbeat")
    check(heartbeat.status_code == 200, "MySQL 故障时心跳应继续可用")

    broken_nickname = f"test_outage_login_{run_id}"
    broken_login = broken.post("/login", data={"nickname": broken_nickname})
    check(broken_login.status_code == 503, "MySQL 故障时登录应返回 503")
    check(
        not client.sismember(f"{prefix}nicknames", broken_nickname),
        "登录失败后昵称占位未回滚",
    )
    print(
        "[PASS] MySQL 降级：最近消息/发送/心跳可用；历史 503 有提示；"
        "新登录受限且昵称占位已回滚"
    )

    assurance = start_archiver()
    wait_until(
        lambda: mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
            (f"test_recover_{run_id}", content),
        )
        == 1,
        15,
        "MySQL 恢复后补写故障期间消息",
    )
    print("[PASS] MySQL 恢复：归档程序补写故障期间消息，对账差异 0")
    return assurance


def part_kill(run_id):
    client, prefix = redis_client()
    pending_key = f"{prefix}messages:pending"
    hot_key = f"{prefix}messages:hot"
    nickname = f"test_kill_{run_id}"
    content = f"KILL-{run_id}"

    script = "\n".join(
        [
            "import os",
            "import sys",
            f"sys.path.insert(0, {str(ROOT_DIR)!r})",
            "from src.config import Config",
            "from src.services import build_chat_service",
            f"message = build_chat_service(Config).send({nickname!r}, {content!r})",
            'print(message["idempotency_key"], flush=True)',
            "os._exit(9)",
        ]
    )
    with tempfile.NamedTemporaryFile(
        "w", suffix=".py", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(script)
        script_path = handle.name

    result = subprocess.run(
        [sys.executable, script_path],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    check(result.returncode == 9, f"发送进程未按预期强杀：{result.returncode}")
    idempotency_key = result.stdout.strip()
    check(idempotency_key, "未取得被强杀消息的幂等键")
    kill_time = time.time()

    wait_until(
        lambda: mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE idempotency_key = %s",
            (idempotency_key,),
        )
        == 0,
        2,
        "强杀时消息尚未入库",
    )
    hot_contents = [json.loads(item)["content"] for item in client.lrange(hot_key, 0, -1)]
    check(content in hot_contents, "强杀前消息未写入 Redis 热窗口")
    pending_keys = [
        json.loads(item)["idempotency_key"] for item in client.lrange(pending_key, 0, -1)
    ]
    check(idempotency_key in pending_keys, "强杀前消息未写入待归档队列")
    print(
        f"[PASS] 进程强杀条件：发送写入 Redis 后子进程立即 os._exit(9)，"
        f"幂等键={idempotency_key}，MySQL 尚无记录"
    )

    time.sleep(2)
    assurance = start_archiver()
    wait_until(
        lambda: mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE idempotency_key = %s",
            (idempotency_key,),
        )
        == 1,
        15,
        "归档程序恢复后补写强杀消息",
    )
    window = time.time() - kill_time
    print(
        f"[PASS] 进程强杀恢复：停机 2 秒实测丢失 0 条，"
        f"从强杀到 MySQL 可查时间窗={window:.2f}s"
    )
    return assurance


def part_order(app, normal_client, run_id, assurance):
    client, prefix = redis_client()
    pending_key = f"{prefix}messages:pending"
    processing_key = f"{prefix}messages:processing"
    nickname = f"test_recover_{run_id}"
    contents = [f"ORDER-{run_id}-{index:02d}" for index in range(20)]

    wait_until(
        lambda: client.llen(pending_key) == 0,
        10,
        "归档顺序测试前积压清空",
    )
    stop_archiver(assurance)

    for content in contents:
        response = normal_client.post("/messages", data={"content": content})
        check(response.status_code == 303, "顺序测试消息发送失败")
    check(client.llen(pending_key) == 20, "顺序测试待归档数量不正确")

    moved = client.rpoplpush(pending_key, processing_key)
    check(moved is not None, "无法模拟归档中断")

    assurance = start_archiver()
    wait_until(
        lambda: client.llen(pending_key) == 0 and client.llen(processing_key) == 0,
        20,
        "顺序测试归档完成",
    )
    wait_until(
        lambda: mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
        )
        >= 20,
        10,
        "顺序测试消息入库",
    )

    db_contents = [
        row[0]
        for row in fetch_rows(
            "SELECT content FROM messages WHERE nickname = %s "
            "AND content LIKE %s ORDER BY id ASC",
            (nickname, f"ORDER-{run_id}-%"),
        )
    ]
    check(db_contents == contents, "归档重启后 MySQL 顺序与发送顺序不一致")

    history_html = normal_client.get("/history").get_data(as_text=True)
    history_contents = re.findall(rf"ORDER-{run_id}-\d{{2}}", history_html)
    check(history_contents == list(reversed(contents)), "历史首页展示顺序不稳定")
    history_ids = [int(value) for value in re.findall(r'data-message-id="(\d+)"', history_html)]
    check(history_ids == sorted(history_ids, reverse=True), "历史首页 ID 非降序")
    print(
        "[PASS] 归档重启顺序：20 条消息入库顺序与发送顺序一致，"
        "历史首页按 ID 降序稳定展示"
    )
    return assurance


def main():
    run_id = uuid.uuid4().hex[:8]
    app = create_app()
    app.config.update(TESTING=True)
    normal_client = app.test_client()
    nickname = f"test_recover_{run_id}"
    login(normal_client, nickname)
    token = normal_client.get_cookie(Config.SESSION_COOKIE_NAME).value
    check(token, "正常用户会话令牌缺失")
    normal_client.get("/chatroom")

    _, prefix = redis_client()
    archiver = start_archiver()
    try:
        wait_until(
            lambda: redis_client()[0].llen(f"{prefix}messages:pending") == 0,
            15,
            "归档程序启动并清空积压",
        )
        part_rebuild(run_id)
        stop_archiver(archiver)
        archiver = part_outage(app, normal_client, token, run_id)
        stop_archiver(archiver)
        archiver = part_kill(run_id)
        archiver = part_order(app, normal_client, run_id, archiver)
        print("ACCEPTANCE RESULT: 重建、降级、强杀与恢复顺序全部通过")
    finally:
        stop_archiver(archiver)
        client, _ = redis_client()
        for member in client.smembers(f"{prefix}online"):
            if member.startswith("test_"):
                client.srem(f"{prefix}online", member)
                client.hdel(f"{prefix}activity", member)


if __name__ == "__main__":
    main()
