import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import pymysql
import redis

from src.config import Config
from tests.support import (
    check,
    start_archiver,
    stop_archiver,
    wait_until,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
MESSAGE_COUNT = 20


def init_database(database):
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


def drop_database(database):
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


def build_messages(scenario, run_id):
    now = datetime.now()
    return [
        {
            "idempotency_key": str(uuid.uuid4()),
            "nickname": f"test_crash_{scenario[0]}_{run_id}",
            "content": f"CRASH-{scenario}-{run_id}-{index:02d}",
            "sent_at": now.isoformat(sep=" ", timespec="microseconds"),
        }
        for index in range(MESSAGE_COUNT)
    ]


def scalar(database, sql, args):
    connection = pymysql.connect(
        host=Config.MYSQL_HOST,
        port=Config.MYSQL_PORT,
        user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD,
        database=database,
        charset="utf8mb4",
        connect_timeout=5,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()[0]
    finally:
        connection.close()


def insert_messages(database, messages):
    connection = pymysql.connect(
        host=Config.MYSQL_HOST,
        port=Config.MYSQL_PORT,
        user=Config.MYSQL_USER,
        password=Config.MYSQL_PASSWORD,
        database=database,
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=5,
    )
    try:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO messages "
                "(idempotency_key, nickname, content, sent_at) "
                "VALUES (%s, %s, %s, %s)",
                [
                    (
                        message["idempotency_key"],
                        message["nickname"],
                        message["content"],
                        message["sent_at"],
                    )
                    for message in messages
                ],
            )
        connection.commit()
    finally:
        connection.close()


def read_stats(client, prefix):
    return client.hgetall(f"{prefix}archive:stats")


def run_scenario(run_id, database, scenario, require_stats):
    prefix = f"{Config.REDIS_PREFIX}crash_{scenario}_{run_id}:"
    processing_key = f"{prefix}messages:processing"
    pending_key = f"{prefix}messages:pending"
    client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )
    messages = build_messages(scenario, run_id)
    nickname = messages[0]["nickname"]

    if scenario == "before_commit":
        for message in messages:
            client.rpush(processing_key, json.dumps(message, ensure_ascii=False))
        before_rows = 0
    else:
        insert_messages(database, messages)
        for message in messages:
            client.rpush(processing_key, json.dumps(message, ensure_ascii=False))
        before_rows = MESSAGE_COUNT

    archiver = start_archiver(
        env={
            "MYSQL_DATABASE": database,
            "REDIS_PREFIX": prefix,
            "PYTHONIOENCODING": "utf-8",
        }
    )
    try:
        wait_until(
            lambda: client.llen(processing_key) == 0 and client.llen(pending_key) == 0,
            20,
            f"{scenario} 中断恢复完成",
        )
        if require_stats:
            wait_until(
                lambda: (
                    read_stats(client, prefix).get("pending_depth") == "0"
                    and read_stats(client, prefix).get("processing_depth") == "0"
                    and int(read_stats(client, prefix).get("processed_total", 0))
                    >= MESSAGE_COUNT
                ),
                5,
                "归档状态刷新到最终值",
            )

        rows = scalar(
            database,
            "SELECT COUNT(*) FROM messages WHERE nickname = %s",
            (nickname,),
        )
        unique = scalar(
            database,
            "SELECT COUNT(DISTINCT idempotency_key) FROM messages WHERE nickname = %s",
            (nickname,),
        )
        stats = read_stats(client, prefix)

        check(rows == MESSAGE_COUNT, f"{scenario} 消息总数应为 20，实际 {rows}")
        check(unique == MESSAGE_COUNT, f"{scenario} 幂等键唯一数应为 20，实际 {unique}")
        check(client.llen(pending_key) == 0, f"{scenario} 待处理队列未清空")
        check(client.llen(processing_key) == 0, f"{scenario} 在途队列未清空")

        if require_stats:
            check(stats, f"{scenario} 缺少 archive:stats")
            check(int(stats.get("recovered_total", 0)) == MESSAGE_COUNT, f"{scenario} 恢复数不正确：{stats}")
            check(int(stats.get("processed_total", 0)) == MESSAGE_COUNT, f"{scenario} 处理数不正确：{stats}")
            check(int(stats.get("failed_total", 0)) == 0, f"{scenario} 失败次数不为 0：{stats}")
            check(int(stats.get("pending_depth", -1)) == 0, f"{scenario} 积压量不为 0：{stats}")
            check(int(stats.get("processing_depth", -1)) == 0, f"{scenario} 在途量不为 0：{stats}")
            expected_inserted = MESSAGE_COUNT if scenario == "before_commit" else 0
            check(
                int(stats.get("inserted_total", 0)) == expected_inserted,
                f"{scenario} 入库数应为 {expected_inserted}：{stats}",
            )
            check(
                int(stats.get("archived_total", 0)) == MESSAGE_COUNT,
                f"{scenario} 归档确认数不正确：{stats}",
            )

        print(
            f"[PASS] {scenario}: before_mysql_rows={before_rows}, "
            f"after_mysql_rows={rows}, unique_keys={unique}, "
            f"pending={client.llen(pending_key)}, processing={client.llen(processing_key)}, "
            f"stats={stats if stats else 'MISSING'}"
        )
        return stats
    finally:
        stop_archiver(archiver)
        for key in client.scan_iter(f"{prefix}*"):
            client.delete(key)


def main():
    parser = argparse.ArgumentParser(description="归档两个中断点的隔离验收")
    parser.add_argument(
        "--require-stats",
        action="store_true",
        help="同时断言 V2 归档状态字段",
    )
    args = parser.parse_args()

    run_id = uuid.uuid4().hex[:8]
    database = f"redis_chatroom_crash_{run_id}"
    init_database(database)
    try:
        run_scenario(run_id, database, "before_commit", args.require_stats)
        run_scenario(run_id, database, "after_commit", args.require_stats)
        if args.require_stats:
            print("V2 RESULT: 2/2 PASSED, STATS VERIFIED")
        else:
            print("BASELINE RESULT: 2/2 DATA PASSED, STATS NOT AVAILABLE")
    finally:
        drop_database(database)


if __name__ == "__main__":
    main()
