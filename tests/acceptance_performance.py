import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymysql

from src.app import create_app
from src.config import Config
from tests.support import (
    check,
    login,
    p95,
    redis_client,
    start_archiver,
    stop_archiver,
    wait_until,
)

ROOT_DIR = Path(__file__).resolve().parent.parent


def init_perf_database(database):
    sql = (ROOT_DIR / "sql" / "001_init.sql").read_text(encoding="utf-8")
    sql = sql.replace("`redis_chatroom`", f"`{database}`")
    connection = pymysql.connect(
        host=Config.MYSQL_HOST,
        port=Config.MYSQL_PORT,
        user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
    )
    try:
        with connection.cursor() as cursor:
            for statement in sql.split(";"):
                if statement.strip():
                    cursor.execute(statement)
    finally:
        connection.close()


def drop_perf_database(database):
    connection = pymysql.connect(
        host=Config.MYSQL_HOST,
        port=Config.MYSQL_PORT,
        user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")
    finally:
        connection.close()


def main():
    run_id = uuid.uuid4().hex[:8]
    database = f"redis_chatroom_perf_{run_id}"
    prefix = f"{Config.REDIS_PREFIX}perf_{run_id}:"
    perf_config = type(
        "PerfConfig",
        (Config,),
        {"MYSQL_DATABASE": database, "REDIS_PREFIX": prefix},
    )

    init_perf_database(database)
    app = create_app(perf_config)
    app.config.update(TESTING=True)

    def perf_scalar(sql, args):
        connection = pymysql.connect(**perf_config.mysql_settings())
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, args)
                return cursor.fetchone()[0]
        finally:
            connection.close()

    redis_handle, perf_prefix = redis_client(prefix)
    pending_key = f"{perf_prefix}messages:pending"
    hot_key = f"{perf_prefix}messages:hot"

    archiver = start_archiver(
        env={
            "MYSQL_DATABASE": database,
            "REDIS_PREFIX": prefix,
            "PYTHONIOENCODING": "utf-8",
        }
    )
    try:
        wait_until(
            lambda: redis_handle.llen(pending_key) == 0,
            15,
            "隔离归档程序启动",
        )
        nickname = f"test_perf_{run_id}"
        client = app.test_client()
        login(client, nickname)
        token = client.get_cookie(perf_config.SESSION_COOKIE_NAME).value
        check(token, "性能测试会话令牌缺失")

        nickname_rounds = []
        for round_index in range(10):
            round_nickname = f"test_perf_nick_{run_id}_{round_index}"

            def try_login(_):
                return app.test_client().post(
                    "/login", data={"nickname": round_nickname}
                ).status_code

            with ThreadPoolExecutor(max_workers=10) as executor:
                statuses = list(executor.map(try_login, range(10)))
            check(
                statuses.count(303) == 1,
                f"第 {round_index + 1} 轮昵称并发异常：{statuses}",
            )
            check(
                perf_scalar(
                    "SELECT COUNT(*) FROM accounts WHERE nickname = %s",
                    (round_nickname,),
                )
                == 1,
                "并发昵称在账号表行数不为 1",
            )
            nickname_rounds.append(statuses.count(303))
        print(
            f"[PASS] 10 线程 × 10 轮昵称唯一：10 轮均仅 1 次成功，"
            f"每轮账号表 1 行，成功计数={nickname_rounds}"
        )

        dedup_rounds = []
        for round_index in range(10):
            content = f"PERFDUP-{run_id}-{round_index:02d}"

            def try_send(_):
                concurrent_client = app.test_client()
                concurrent_client.set_cookie(perf_config.SESSION_COOKIE_NAME, token)
                return concurrent_client.post(
                    "/messages", data={"content": content}
                ).status_code

            with ThreadPoolExecutor(max_workers=10) as executor:
                statuses = list(executor.map(try_send, range(10)))
            check(
                statuses.count(303) == 1 and statuses.count(429) == 9,
                f"第 {round_index + 1} 轮限流并发异常：{statuses}",
            )
            wait_until(
                lambda content=content: perf_scalar(
                    "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
                    (nickname, content),
                )
                == 1,
                10,
                "并发重复消息仅归档一次",
            )
            dedup_rounds.append(1)
        print(
            f"[PASS] 10 线程 × 10 轮重复限流：每轮 1 次 303、9 次 429，"
            f"每轮 MySQL 仅 1 条，成功计数={dedup_rounds}"
        )

        small_samples = []
        for index in range(200):
            content = f"P95SMALL-{run_id}-{index:03d}"
            started = time.perf_counter()
            response = client.post("/messages", data={"content": content})
            elapsed = (time.perf_counter() - started) * 1000
            check(response.status_code == 303, "小数据量发送失败")
            small_samples.append(elapsed)
        small_p95 = p95(small_samples)
        check(small_p95 <= 100, f"小数据量 P95 超过 100ms：{small_p95:.2f}ms")
        print(
            f"[PASS] 小数据量发送 P95：样本=200，库内消息=10 条，"
            f"P95={small_p95:.2f}ms（目标 ≤100ms）"
        )

        for index in range(900):
            content = f"FILL-{run_id}-{index:03d}"
            response = client.post("/messages", data={"content": content})
            check(response.status_code == 303, "填充消息发送失败")
        wait_until(
            lambda: perf_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
            )
            >= 1110,
            60,
            "累计消息归档到 1110 条",
        )
        before_large = perf_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
        )

        large_samples = []
        for index in range(200):
            content = f"P95LARGE-{run_id}-{index:03d}"
            started = time.perf_counter()
            response = client.post("/messages", data={"content": content})
            elapsed = (time.perf_counter() - started) * 1000
            check(response.status_code == 303, "大数据量发送失败")
            large_samples.append(elapsed)
        large_p95 = p95(large_samples)
        check(large_p95 <= 100, f"大数据量 P95 超过 100ms：{large_p95:.2f}ms")
        print(
            f"[PASS] 大数据量发送 P95：样本=200，库内消息={before_large} 条，"
            f"P95={large_p95:.2f}ms（目标 ≤100ms）"
        )

        latency_samples = []
        for index in range(30):
            content = f"LATPERF-{run_id}-{index:02d}"
            started = time.perf_counter()
            response = client.post("/messages", data={"content": content})
            check(response.status_code == 303, "时延样本发送失败")
            wait_until(
                lambda content=content: perf_scalar(
                    "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
                    (nickname, content),
                )
                == 1,
                3,
                "消息 3 秒内写入 MySQL",
                interval=0.02,
            )
            latency_samples.append((time.perf_counter() - started) * 1000)
        latency_p95 = p95(latency_samples)
        latency_max = max(latency_samples)
        check(latency_max <= 3000, f"发送到 MySQL 时延超过 3 秒：{latency_max:.2f}ms")
        print(
            f"[PASS] 发送到 MySQL 时延：样本=30，P95={latency_p95:.2f}ms，"
            f"最大={latency_max:.2f}ms（目标 ≤3000ms）"
        )

        total = perf_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
        )
        wait_until(
            lambda: redis_handle.llen(pending_key) == 0,
            15,
            "性能测试积压归档完成",
        )
        hot_length = redis_handle.llen(hot_key)
        check(hot_length <= 200, f"性能测试热窗口超过 200：{hot_length}")
        check(total == 1340, f"性能测试总入库应为 1340，实际 {total}")
        print(
            f"[PASS] 性能对账：本批入库={total} 条，待归档=0，热窗口={hot_length} 条"
        )
        print("ACCEPTANCE RESULT: 并发与性能验收全部通过")
    finally:
        stop_archiver(archiver)
        for key in redis_handle.scan_iter(f"{prefix}*"):
            redis_handle.delete(key)
        drop_perf_database(database)


if __name__ == "__main__":
    main()
