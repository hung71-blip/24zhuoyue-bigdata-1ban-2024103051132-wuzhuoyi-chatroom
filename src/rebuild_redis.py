import argparse
import json

import redis

from .config import Config


def fetch_accounts(connection, pattern):
    with connection.cursor() as cursor:
        if pattern:
            cursor.execute(
                "SELECT nickname FROM accounts WHERE nickname LIKE %s ORDER BY nickname",
                (pattern,),
            )
        else:
            cursor.execute("SELECT nickname FROM accounts ORDER BY nickname")
        return [row[0] for row in cursor.fetchall()]


def fetch_messages(connection, pattern, hot_size):
    with connection.cursor() as cursor:
        if pattern:
            cursor.execute(
                "SELECT id, idempotency_key, nickname, content, sent_at "
                "FROM messages WHERE nickname LIKE %s ORDER BY id DESC LIMIT %s",
                (pattern, hot_size),
            )
        else:
            cursor.execute(
                "SELECT id, idempotency_key, nickname, content, sent_at "
                "FROM messages ORDER BY id DESC LIMIT %s",
                (hot_size,),
            )
        rows = cursor.fetchall()
    return [
        {
            "id": row[0],
            "idempotency_key": row[1],
            "nickname": row[2],
            "content": row[3],
            "sent_at": row[4].isoformat(sep=" ", timespec="microseconds")
            if hasattr(row[4], "isoformat")
            else str(row[4]),
        }
        for row in rows
    ]


def main():
    parser = argparse.ArgumentParser(description="从 MySQL 重建 Redis 昵称集合和热消息窗口")
    parser.add_argument("--prefix", default=Config.REDIS_PREFIX)
    parser.add_argument(
        "--nickname-pattern",
        default=None,
        help="只重建匹配该 SQL LIKE 模式的昵称和消息，用于隔离测试",
    )
    parser.add_argument("--hot-size", type=int, default=Config.MESSAGE_HOT_WINDOW)
    args = parser.parse_args()

    from .storage import MySQLStorage

    mysql = MySQLStorage(Config).connect()
    try:
        expected_nicknames = fetch_accounts(mysql, args.nickname_pattern)
        expected_messages = fetch_messages(mysql, args.nickname_pattern, args.hot_size)
    finally:
        mysql.close()

    client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )
    nickname_key = f"{args.prefix}nicknames"
    hot_key = f"{args.prefix}messages:hot"

    client.delete(nickname_key, hot_key)
    if expected_nicknames:
        client.sadd(nickname_key, *expected_nicknames)
    if expected_messages:
        client.rpush(
            hot_key,
            *[json.dumps(message, ensure_ascii=False) for message in expected_messages],
        )

    actual_nicknames = set(client.smembers(nickname_key))
    expected_nickname_set = set(expected_nicknames)
    nickname_diff = len(expected_nickname_set ^ actual_nicknames)

    expected_hot = [message["idempotency_key"] for message in expected_messages]
    actual_hot = [
        json.loads(item)["idempotency_key"] for item in client.lrange(hot_key, 0, -1)
    ]
    hot_diff = abs(len(expected_hot) - len(actual_hot)) + sum(
        1
        for expected, actual in zip(expected_hot, actual_hot)
        if expected != actual
    )

    print(f"prefix={args.prefix}")
    print(f"nickname_pattern={args.nickname_pattern or '*'}")
    print(f"rebuilt_nicknames={len(expected_nicknames)}")
    print(f"rebuilt_hot_messages={len(expected_messages)}")
    print(f"nickname_diff={nickname_diff}")
    print(f"hot_diff={hot_diff}")
    if nickname_diff == 0 and hot_diff == 0:
        print("REBUILD RESULT: PASSED (nickname_diff=0, hot_diff=0)")
    else:
        print("REBUILD RESULT: FAILED")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
