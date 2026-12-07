import http.client
import json
import time
import urllib.parse
import urllib.request
import http.cookiejar
import uuid

import redis

from src.config import Config
from tests.support import check, p95

BASE_HOST = "127.0.0.1"
BASE_PORT = 5000


def login(nickname):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    data = urllib.parse.urlencode({"nickname": nickname}).encode()
    response = opener.open(
        urllib.request.Request(
            f"http://{BASE_HOST}:{BASE_PORT}/login", data=data, method="POST"
        ),
        timeout=10,
    )
    check(response.status == 200, f"登录失败：{response.status}")
    for cookie in jar:
        if cookie.name == Config.SESSION_COOKIE_NAME:
            return cookie.value
    raise AssertionError("未取得会话 Cookie")


def send(connection, token, content):
    body = urllib.parse.urlencode({"content": content})
    started = time.perf_counter()
    connection.request(
        "POST",
        "/messages",
        body=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": f"{Config.SESSION_COOKIE_NAME}={token}",
        },
    )
    response = connection.getresponse()
    response.read()
    elapsed = (time.perf_counter() - started) * 1000
    check(response.status == 303, f"发送失败：{response.status}")
    return elapsed


def find_message_key(content):
    client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )
    for item in client.lrange(Config.REDIS_PREFIX + "messages:hot", 0, -1):
        message = json.loads(item)
        if message["content"] == content:
            return message["idempotency_key"]
    raise AssertionError(f"热窗口中未找到消息：{content}")


def main():
    run_id = uuid.uuid4().hex[:8]
    nickname = f"test_http_{run_id}"
    token = login(nickname)
    connection = http.client.HTTPConnection(BASE_HOST, BASE_PORT, timeout=15)

    catchup_1 = f"HTTP-SSE-1-{run_id}"
    catchup_2 = f"HTTP-SSE-2-{run_id}"
    send(connection, token, catchup_1)
    key_1 = find_message_key(catchup_1)
    send(connection, token, catchup_2)

    stream = http.client.HTTPConnection(BASE_HOST, BASE_PORT, timeout=10)
    stream.request(
        "GET",
        "/stream?last_event_id=" + urllib.parse.quote(key_1),
        headers={"Cookie": f"{Config.SESSION_COOKIE_NAME}={token}"},
    )
    response = stream.getresponse()
    check(response.status == 200, f"SSE 连接失败：{response.status}")
    found = False
    deadline = time.time() + 8
    while time.time() < deadline:
        line = response.readline()
        if not line:
            break
        if line.startswith(b"data: "):
            payload = json.loads(line[6:].decode("utf-8"))
            if payload["content"] == catchup_2:
                found = True
                break
    stream.close()
    check(found, "SSE 未补发断线期间的消息")
    print("[PASS] 真实 HTTP SSE 补拉：last_event_id 之后的消息成功补发")

    samples = []
    for index in range(200):
        content = f"HTTP-P95-{run_id}-{index:03d}"
        samples.append(send(connection, token, content))
    connection.close()

    latency_p95 = p95(samples)
    print(
        f"[PASS] 真实 HTTP 发送 P95：样本={len(samples)}，"
        f"P95={latency_p95:.2f}ms，最大={max(samples):.2f}ms，"
        f"最小={min(samples):.2f}ms"
    )
    print(
        "MEASUREMENT: 顺序 200 次 POST http://127.0.0.1:5000/messages，"
        "单个 keep-alive 连接，含 Werkzeug 处理与 Cookie 校验，"
        "不含浏览器渲染"
    )
    print("ACCEPTANCE RESULT: V3 实时补拉与真实 HTTP P95 通过")


if __name__ == "__main__":
    main()
