import json
import re
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymysql
import redis

from src.app import create_app
from src.config import Config

ROOT_DIR = Path(__file__).resolve().parent.parent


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


def mysql_row(sql, args):
    connection = pymysql.connect(**Config.mysql_settings())
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()
    finally:
        connection.close()


def wait_until(predicate, timeout_seconds, description, interval=0.1):
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    raise AssertionError(f"等待超时：{description}")


def login(client, nickname):
    response = client.post("/login", data={"nickname": nickname})
    check(response.status_code == 303, f"昵称登录失败：{response.status_code}")
    return response


def start_archiver(log_handle):
    process = subprocess.Popen(
        [sys.executable, "-m", "src.archiver"],
        cwd=str(ROOT_DIR),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    time.sleep(0.4)
    return process


def stop_archiver(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main():
    app = create_app()
    app.config.update(TESTING=True)
    run_id = uuid.uuid4().hex[:8]
    nickname_a = f"test_msg_a_{run_id}"
    nickname_b = f"test_msg_b_{run_id}"
    nickname_c = f"test_msg_c_{run_id}"

    redis_client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )
    hot_key = f"{Config.REDIS_PREFIX}messages:hot"
    pending_key = f"{Config.REDIS_PREFIX}messages:pending"
    processing_key = f"{Config.REDIS_PREFIX}messages:processing"
    online_key = f"{Config.REDIS_PREFIX}online"
    activity_key = f"{Config.REDIS_PREFIX}activity"

    for member in redis_client.smembers(online_key):
        if member.startswith("test_"):
            redis_client.srem(online_key, member)
            redis_client.hdel(activity_key, member)

    log_handle = tempfile.NamedTemporaryFile(
        prefix="redis_chatroom_archiver_", suffix=".log", delete=False
    )
    archiver = None
    try:
        archiver = start_archiver(log_handle)
        wait_until(
            lambda: redis_client.llen(pending_key) == 0,
            15,
            "归档程序启动并清空积压",
        )

        client_a = app.test_client()
        login(client_a, nickname_a)
        chatroom_page = client_a.get("/chatroom")
        check(chatroom_page.status_code == 200, "登录后聊天室页面不可用")

        latency_content = f"LAT-{run_id}"
        latency_started = time.perf_counter()
        response = client_a.post("/messages", data={"content": latency_content})
        check(response.status_code == 303, f"发送消息失败：{response.status_code}")
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
                (nickname_a, latency_content),
            )
            == 1,
            3,
            "消息 3 秒内写入 MySQL",
            interval=0.05,
        )
        latency = time.perf_counter() - latency_started
        check(latency <= 3, f"归档时延超过 3 秒：{latency:.2f}s")
        print(f"[PASS] 消息落库时延：{latency:.2f}s（要求不超过 3 秒）")

        accepted_a = 1
        f3_contents = [f"F3-{run_id}-{index:02d}" for index in range(30)]
        for content in f3_contents:
            response = client_a.post("/messages", data={"content": content})
            check(response.status_code == 303, f"F3 消息发送失败：{response.status_code}")
            accepted_a += 1
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname_a,)
            )
            == accepted_a,
            6,
            "30 条 F3 消息归档完成",
        )

        page = client_a.get("/chatroom")
        html = page.get_data(as_text=True)
        rendered = html.count('class="message"')
        check(rendered == 20, f"首屏消息应为 20 条，实际为 {rendered}")
        for content in f3_contents[-20:]:
            check(content in html, f"首屏缺少最新消息：{content}")
        for content in f3_contents[:10]:
            check(content not in html, f"首屏不应出现更早消息：{content}")
        check(nickname_a in html, "首屏缺少昵称")
        check(
            re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", html) is not None,
            "首屏缺少发送时间",
        )
        print(
            f"[PASS] F3 首屏：渲染 20 条，含昵称、内容、发送时间；"
            f"最新消息 {f3_contents[-1]} 可见，最早 {f3_contents[0]} 不在首屏"
        )

        content_500 = "边" * 500
        response = client_a.post("/messages", data={"content": content_500})
        check(response.status_code == 303, "500 字消息被错误拒绝")
        accepted_a += 1
        content_501 = "超" * 501
        response = client_a.post("/messages", data={"content": content_501})
        check(response.status_code == 400, "501 字消息未被拒绝")
        check("500" in response.get_data(as_text=True), "501 字提示未说明上限")
        print("[PASS] F4 长度边界：500 字接受（303），501 字拒绝（400）")

        duplicate_content = f"DUP-{run_id}"
        first = client_a.post("/messages", data={"content": duplicate_content})
        check(first.status_code == 303, "重复测试首条消息发送失败")
        accepted_a += 1
        second = client_a.post("/messages", data={"content": duplicate_content})
        check(second.status_code == 429, f"重复消息未被拒绝：{second.status_code}")
        match = re.search(r"请 (\d+) 秒后再试", second.get_data(as_text=True))
        check(match is not None, "重复提示缺少剩余秒数")
        remaining = int(match.group(1))
        check(1 <= remaining <= 120, f"剩余秒数异常：{remaining}")
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
                (nickname_a, duplicate_content),
            )
            == 1,
            5,
            "重复消息仅归档一次",
        )
        print(
            f"[PASS] F4 重复发送：第二次 429，提示剩余 {remaining} 秒，MySQL 仅 1 条"
        )

        concurrency_content = f"CONC-{run_id}"
        token_a = client_a.get_cookie(Config.SESSION_COOKIE_NAME).value

        def concurrent_send(_):
            client = app.test_client()
            client.set_cookie(Config.SESSION_COOKIE_NAME, token_a)
            result = client.post("/messages", data={"content": concurrency_content})
            return result.status_code

        with ThreadPoolExecutor(max_workers=10) as executor:
            statuses = list(executor.map(concurrent_send, range(10)))
        check(statuses.count(303) == 1, f"并发发送成功次数应为 1：{statuses}")
        check(statuses.count(429) == 9, f"并发发送拒绝次数应为 9：{statuses}")
        accepted_a += 1
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s AND content = %s",
                (nickname_a, concurrency_content),
            )
            == 1,
            5,
            "并发重复消息仅归档一次",
        )
        print(
            f"[PASS] F4 原子重复判定：10 路并发相同内容仅 1 次 303，9 次 429，状态={statuses}"
        )

        client_b = app.test_client()
        login(client_b, nickname_b)
        check(client_b.get("/chatroom").status_code == 200, "B 用户进入聊天室失败")

        heartbeat_a = client_a.post("/heartbeat")
        heartbeat_data = heartbeat_a.get_json()
        check(heartbeat_a.status_code == 200, "心跳接口失败")
        check(
            nickname_a in heartbeat_data["online_nicknames"]
            and nickname_b in heartbeat_data["online_nicknames"],
            f"在线列表缺少测试用户：{heartbeat_data}",
        )
        check(heartbeat_data["online_count"] >= 2, "在线人数不正确")
        print(
            f"[PASS] F5 在线状态：心跳返回在线人数 {heartbeat_data['online_count']}，"
            f"包含 {nickname_a} 与 {nickname_b}"
        )

        token_b = client_b.get_cookie(Config.SESSION_COOKIE_NAME).value
        logout_b = client_b.post("/logout")
        check(logout_b.status_code == 303, "登出接口失败")
        check(nickname_b not in redis_client.smembers(online_key), "登出后仍在线")
        check(
            not redis_client.exists(f"{Config.REDIS_PREFIX}session:{token_b}"),
            "登出后会话令牌未删除",
        )
        heartbeat_after_logout = client_a.post("/heartbeat").get_json()
        check(
            nickname_b not in heartbeat_after_logout["online_nicknames"],
            "登出用户仍出现在在线列表",
        )
        print(
            f"[PASS] F5 主动登出：{nickname_b} 离线，会话令牌删除，在线列表已移除"
        )

        client_c = app.test_client()
        login(client_c, nickname_c)
        check(client_c.get("/chatroom").status_code == 200, "C 用户进入聊天室失败")

        session_key_a = f"{Config.REDIS_PREFIX}session:{token_a}"
        redis_client.hset(activity_key, nickname_a, int(time.time()) - 601)
        heartbeat_c = client_c.post("/heartbeat")
        check(heartbeat_c.status_code == 200, "C 心跳失败")
        online_after_timeout = heartbeat_c.get_json()["online_nicknames"]
        check(nickname_a not in online_after_timeout, "超时用户未被清理出在线列表")
        session_ttl_a = redis_client.ttl(session_key_a)
        check(0 < session_ttl_a <= 1800, f"超时清理不应影响会话 TTL：{session_ttl_a}")
        reenter = client_a.get("/chatroom")
        check(reenter.status_code == 200, "会话仍有效时应能重新进入聊天室")
        check(
            nickname_a in redis_client.smembers(online_key),
            "重新进入后未恢复在线状态",
        )
        redis_client.delete(session_key_a)
        after_delete = client_a.get("/chatroom")
        check(after_delete.status_code == 302, "删除会话后未跳转")
        check(
            after_delete.headers.get("Location", "").endswith("/login"),
            "删除会话后未跳回登录页",
        )
        print(
            f"[PASS] F5 超时与会话分离：10 分钟无活动后 {nickname_a} 离线，"
            f"但会话 TTL 仍为 {session_ttl_a}s；删除令牌后访问聊天室返回 302 /login"
        )

        wait_until(
            lambda: redis_client.llen(pending_key) == 0,
            10,
            "停止归档前积压清空",
        )
        stop_archiver(archiver)
        archiver = None

        token_c = client_c.get_cookie(Config.SESSION_COOKIE_NAME).value
        check(token_c, "C 用户会话令牌缺失")
        bulk_contents = [f"BULK-{run_id}-{index:03d}" for index in range(210)]
        for content in bulk_contents:
            response = client_c.post("/messages", data={"content": content})
            check(response.status_code == 303, f"批量消息发送失败：{response.status_code}")

        hot_length = redis_client.llen(hot_key)
        pending_length = redis_client.llen(pending_key)
        check(hot_length == Config.MESSAGE_HOT_WINDOW, f"热窗口长度异常：{hot_length}")
        check(pending_length == 210, f"待归档消息数异常：{pending_length}")
        check(
            mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname_c,)
            )
            == 0,
            "归档停止期间仍写入了 MySQL",
        )
        print(
            f"[PASS] F7 热窗口上限：发送 210 条后热窗口长度={hot_length}，"
            f"待归档={pending_length}；未归档消息未因裁剪丢失，MySQL 仍为 0 条"
        )

        in_flight = redis_client.rpoplpush(pending_key, processing_key)
        check(in_flight is not None, "无法模拟在途消息")
        print("[INFO] 已模拟归档进程中断：1 条消息滞留在 processing 列表")

        archiver = start_archiver(log_handle)
        wait_until(
            lambda: redis_client.llen(pending_key) == 0
            and redis_client.llen(processing_key) == 0,
            30,
            "归档程序重启后清空积压与在途消息",
        )
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname_c,)
            )
            == 210,
            10,
            "重启后 210 条积压消息归档完成",
        )
        print(
            "[PASS] 归档重启补写：停止归档期间积压 210 条，重启后全部写入 MySQL，"
            "含 1 条在途消息恢复"
        )

        total_rows, distinct_keys = mysql_row(
            "SELECT COUNT(*), COUNT(DISTINCT idempotency_key) FROM messages", ()
        )
        check(total_rows == distinct_keys, "存在重复幂等键")
        expected_a = accepted_a
        rows_a = mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname_a,)
        )
        rows_c = mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname_c,)
        )
        check(rows_a == expected_a, f"{nickname_a} 归档数应为 {expected_a}，实际 {rows_a}")
        check(rows_c == 210, f"{nickname_c} 归档数应为 210，实际 {rows_c}")
        check(redis_client.llen(hot_key) == Config.MESSAGE_HOT_WINDOW, "归档后热窗口超限")
        print(
            f"[PASS] 归档完整性：{nickname_a}={rows_a} 条，{nickname_c}=210 条，"
            f"全库幂等键 {distinct_keys} 个且无重复，热窗口保持 200 条"
        )

        redis_client.delete(hot_key)
        backfill_page = client_c.get("/chatroom")
        check(backfill_page.status_code == 200, "回源后聊天室不可用")
        backfill_html = backfill_page.get_data(as_text=True)
        check(
            redis_client.llen(hot_key) == Config.MESSAGE_HOT_WINDOW,
            f"回填后热窗口长度异常：{redis_client.llen(hot_key)}",
        )
        check(bulk_contents[-1] in backfill_html, "回填首屏缺少最新消息")
        check(bulk_contents[-20] in backfill_html, "回填首屏缺少第 20 条消息")
        check(bulk_contents[-21] not in backfill_html, "回填首屏出现了 20 条之外的消息")
        print(
            f"[PASS] 热窗口回源：清空后从 MySQL 回填最近 200 条，"
            f"当前长度={redis_client.llen(hot_key)}，首屏仍为 20 条"
        )

        regression = subprocess.run(
            [sys.executable, "-m", "tests.acceptance_login"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        print(regression.stdout.strip())
        if regression.returncode != 0:
            raise AssertionError(f"第一阶段回归失败：{regression.stderr}")
        check(
            "ACCEPTANCE RESULT: 3/3 PASSED" in regression.stdout,
            "第一阶段回归结果不完整",
        )
        print("[PASS] 第一阶段回归：登录、并发唯一、会话删除 3/3 仍然通过")

        print("ACCEPTANCE RESULT: F3/F4/F5 + 归档全部通过")
    finally:
        stop_archiver(archiver)
        for member in redis_client.smembers(online_key):
            if member.startswith("test_"):
                redis_client.srem(online_key, member)
                redis_client.hdel(activity_key, member)
        for key in redis_client.scan_iter(f"{Config.REDIS_PREFIX}session:*"):
            value = redis_client.get(key)
            if value and value.startswith("test_"):
                redis_client.delete(key)
        log_handle.close()


if __name__ == "__main__":
    main()
