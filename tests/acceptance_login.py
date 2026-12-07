import uuid
from concurrent.futures import ThreadPoolExecutor

import pymysql
import redis

from src.app import create_app
from src.config import Config


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def mysql_scalar(sql, args):
    connection = pymysql.connect(**Config.mysql_settings())
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()[0]
    finally:
        connection.close()


def main():
    app = create_app()
    app.config.update(TESTING=True)
    redis_client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )

    normal_nickname = f"test_normal_{uuid.uuid4().hex[:8]}"
    normal_client = app.test_client()
    response = normal_client.post(
        "/login", data={"nickname": normal_nickname}, follow_redirects=True
    )
    check(response.status_code == 200, f"正常登录失败：HTTP {response.status_code}")
    check(normal_nickname.encode("utf-8") in response.data, "聊天室未显示登录昵称")
    cookie = normal_client.get_cookie(Config.SESSION_COOKIE_NAME)
    check(cookie is not None, "登录成功后未写入会话 Cookie")
    session_key = f"{Config.REDIS_PREFIX}session:{cookie.value}"
    ttl = redis_client.ttl(session_key)
    check(0 < ttl <= 1800, f"会话 TTL 异常：{ttl}")
    print(
        f"[PASS] 正常昵称登录：HTTP 200，nickname={normal_nickname}，"
        f"session_ttl={ttl}s，chatroom=已显示昵称"
    )

    race_nickname = f"test_race_{uuid.uuid4().hex[:8]}"

    def concurrent_login(_):
        client = app.test_client()
        result = client.post(
            "/login", data={"nickname": race_nickname}, follow_redirects=False
        )
        return result.status_code

    with ThreadPoolExecutor(max_workers=10) as executor:
        statuses = list(executor.map(concurrent_login, range(10)))
    success_count = statuses.count(303)
    duplicate_count = statuses.count(409)
    account_rows = mysql_scalar(
        "SELECT COUNT(*) FROM accounts WHERE nickname = %s", (race_nickname,)
    )
    check(success_count == 1, f"并发成功次数应为 1，实际为 {success_count}：{statuses}")
    check(duplicate_count == 9, f"重复拒绝次数应为 9，实际为 {duplicate_count}：{statuses}")
    check(account_rows == 1, f"MySQL 账号行数应为 1，实际为 {account_rows}")
    print(
        f"[PASS] 同一昵称 10 路并发：success={success_count}，duplicate={duplicate_count}，"
        f"mysql_account_rows={account_rows}，nickname={race_nickname}，statuses={statuses}"
    )

    deleted = redis_client.delete(session_key)
    check(deleted == 1, f"删除会话令牌应影响 1 个键，实际为 {deleted}")
    response = normal_client.get("/chatroom", follow_redirects=False)
    location = response.headers.get("Location", "")
    check(response.status_code == 302, f"删除令牌后应返回 302，实际为 {response.status_code}")
    check(location.endswith("/login"), f"删除令牌后应跳回登录页，实际 Location={location}")
    print(
        f"[PASS] 删除会话令牌：deleted_keys={deleted}，GET /chatroom={response.status_code}，"
        f"Location={location}"
    )
    print("ACCEPTANCE RESULT: 3/3 PASSED")


if __name__ == "__main__":
    main()
