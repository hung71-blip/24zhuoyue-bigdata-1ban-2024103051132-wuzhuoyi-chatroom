import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pymysql
import redis

from src.config import Config

ROOT_DIR = Path(__file__).resolve().parent.parent


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def mysql_connection():
    return pymysql.connect(**Config.mysql_settings())


def mysql_scalar(sql, args):
    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()[0]
    finally:
        connection.close()


def mysql_row(sql, args):
    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchone()
    finally:
        connection.close()


def redis_client(prefix=None):
    client = redis.Redis(
        host=Config.REDIS_HOST,
        port=Config.REDIS_PORT,
        db=Config.REDIS_DB,
        decode_responses=True,
        protocol=2,
    )
    if prefix is None:
        return client, Config.REDIS_PREFIX
    return client, prefix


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


def start_archiver(log_handle=None, env=None):
    process_env = {**os.environ, **(env or {})}
    process = subprocess.Popen(
        [sys.executable, "-m", "src.archiver"],
        cwd=str(ROOT_DIR),
        stdout=log_handle if log_handle is not None else subprocess.DEVNULL,
        stderr=subprocess.STDOUT if log_handle is not None else subprocess.DEVNULL,
        env=process_env,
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


def archiver_log_handle():
    return tempfile.NamedTemporaryFile(
        prefix="redis_chatroom_archiver_", suffix=".log", delete=False
    )


def p95(samples):
    ordered = sorted(samples)
    index = max(0, int(0.95 * len(ordered) + 0.999999) - 1)
    return ordered[index]
