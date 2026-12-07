import hashlib
import json
import secrets
import time
import uuid
from datetime import datetime

import pymysql
import redis

from .storage import MySQLStorage, RedisStorage


class InvalidNickname(Exception):
    pass


class NicknameTaken(Exception):
    pass


class StorageUnavailable(Exception):
    pass


class MessageRejected(Exception):
    pass


class EmptyMessage(MessageRejected):
    pass


class MessageTooLong(MessageRejected):
    pass


class DuplicateMessage(MessageRejected):
    def __init__(self, remaining_seconds):
        super().__init__(f"重复消息，请 {remaining_seconds} 秒后再试")
        self.remaining_seconds = remaining_seconds


def _message_from_row(row):
    if len(row) == 5:
        message_id, idempotency_key, nickname, content, sent_at = row
    else:
        message_id = None
        idempotency_key, nickname, content, sent_at = row
    if isinstance(sent_at, datetime):
        sent_at = sent_at.isoformat(sep=" ", timespec="microseconds")
    return {
        "id": message_id,
        "idempotency_key": idempotency_key,
        "nickname": nickname,
        "content": content,
        "sent_at": str(sent_at),
    }


def _display_time(sent_at):
    try:
        return datetime.fromisoformat(str(sent_at)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(sent_at)


class RealtimeService:
    _REFRESH_SESSION_SCRIPT = """
local nickname = redis.call('GET', KEYS[1])
if nickname then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return nickname
"""

    _SEND_MESSAGE_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 then
    local ttl = redis.call('TTL', KEYS[1])
    if ttl < 0 then ttl = 0 end
    return {0, ttl}
end
redis.call('SET', KEYS[1], ARGV[4], 'EX', ARGV[2])
redis.call('LPUSH', KEYS[2], ARGV[1])
redis.call('LTRIM', KEYS[2], 0, tonumber(ARGV[3]) - 1)
redis.call('LPUSH', KEYS[3], ARGV[1])
redis.call('HSET', KEYS[4], ARGV[5], ARGV[6])
return {1, tonumber(ARGV[2])}
"""

    _RESTORE_HOT_SCRIPT = """
if redis.call('LLEN', KEYS[1]) > 0 then
    return -1
end
for i = 1, #ARGV do
    redis.call('RPUSH', KEYS[1], ARGV[i])
end
return redis.call('LLEN', KEYS[1])
"""

    def __init__(self, storage, session_ttl_seconds):
        self.storage = storage
        self.session_ttl_seconds = session_ttl_seconds

    def reserve_nickname(self, nickname):
        try:
            return bool(self.storage.client.sadd(self.storage.key("nicknames"), nickname))
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 昵称占位失败") from exc

    def release_nickname(self, nickname):
        try:
            self.storage.client.srem(self.storage.key("nicknames"), nickname)
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 昵称占位回滚失败") from exc

    def create_session(self, nickname):
        token = secrets.token_urlsafe(32)
        key = self.storage.key(f"session:{token}")
        try:
            created = self.storage.client.set(
                key,
                nickname,
                nx=True,
                ex=self.session_ttl_seconds,
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 会话创建失败") from exc
        if not created:
            raise StorageUnavailable("会话令牌冲突，请重试")
        return token

    def current_nickname(self, token):
        if not token:
            return None
        key = self.storage.key(f"session:{token}")
        try:
            return self.storage.client.eval(
                self._REFRESH_SESSION_SCRIPT,
                1,
                key,
                self.session_ttl_seconds,
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 会话校验失败") from exc

    def revoke_session(self, token):
        if not token:
            return 0
        try:
            return self.storage.client.delete(self.storage.key(f"session:{token}"))
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 会话删除失败") from exc

    def push_message(self, message, hot_window, dedup_seconds):
        dedup_key = self.storage.key(
            "dedup:{nickname}:{digest}".format(
                nickname=message["nickname"],
                digest=hashlib.sha256(message["content"].encode("utf-8")).hexdigest(),
            )
        )
        try:
            accepted, remaining = self.storage.client.eval(
                self._SEND_MESSAGE_SCRIPT,
                4,
                dedup_key,
                self.storage.key("messages:hot"),
                self.storage.key("messages:pending"),
                self.storage.key("activity"),
                json.dumps(message, ensure_ascii=False),
                dedup_seconds,
                hot_window,
                message["idempotency_key"],
                message["nickname"],
                int(time.time()),
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 消息写入失败") from exc
        if not accepted:
            raise DuplicateMessage(int(remaining))

    def hot_messages(self, limit):
        try:
            items = self.storage.client.lrange(
                self.storage.key("messages:hot"), 0, limit - 1
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 热消息读取失败") from exc
        return [json.loads(item) for item in items]

    def hot_length(self):
        try:
            return int(self.storage.client.llen(self.storage.key("messages:hot")))
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 热窗口读取失败") from exc

    def restore_hot_window(self, messages):
        if not messages:
            return 0
        try:
            return int(
                self.storage.client.eval(
                    self._RESTORE_HOT_SCRIPT,
                    1,
                    self.storage.key("messages:hot"),
                    *[json.dumps(message, ensure_ascii=False) for message in messages],
                )
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 热窗口回填失败") from exc

    def acquire_backfill_lock(self, ttl_seconds=10):
        try:
            return bool(
                self.storage.client.set(
                    self.storage.key("lock:backfill"), "1", nx=True, ex=ttl_seconds
                )
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 回填锁获取失败") from exc

    def release_backfill_lock(self):
        try:
            self.storage.client.delete(self.storage.key("lock:backfill"))
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 回填锁释放失败") from exc

    def touch_online(self, nickname):
        now = int(time.time())
        try:
            pipeline = self.storage.client.pipeline()
            pipeline.sadd(self.storage.key("online"), nickname)
            pipeline.hset(self.storage.key("activity"), nickname, now)
            pipeline.execute()
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 在线状态写入失败") from exc

    def remove_online(self, nickname):
        try:
            pipeline = self.storage.client.pipeline()
            pipeline.srem(self.storage.key("online"), nickname)
            pipeline.hdel(self.storage.key("activity"), nickname)
            pipeline.execute()
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 在线状态删除失败") from exc

    def cleanup_online(self, timeout_seconds):
        now = int(time.time())
        try:
            activities = self.storage.client.hgetall(self.storage.key("activity"))
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 活跃时间读取失败") from exc
        stale = []
        for nickname, last_active in activities.items():
            try:
                last_active = int(last_active)
            except (TypeError, ValueError):
                last_active = 0
            if now - last_active >= timeout_seconds:
                stale.append(nickname)
        if stale:
            try:
                pipeline = self.storage.client.pipeline()
                pipeline.srem(self.storage.key("online"), *stale)
                pipeline.hdel(self.storage.key("activity"), *stale)
                pipeline.execute()
            except redis.RedisError as exc:
                raise StorageUnavailable("Redis 过期在线状态清理失败") from exc
        return stale

    def online_snapshot(self, timeout_seconds):
        self.cleanup_online(timeout_seconds)
        try:
            members = sorted(
                self.storage.client.smembers(self.storage.key("online")),
                key=lambda value: value.lower(),
            )
        except redis.RedisError as exc:
            raise StorageUnavailable("Redis 在线集合读取失败") from exc
        return {"count": len(members), "nicknames": members}


class PersistentService:
    def __init__(self, storage):
        self.storage = storage

    def register_account(self, nickname, source_ip):
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO accounts (nickname, last_login_at, status) "
                    "VALUES (%s, NOW(6), 'active')",
                    (nickname,),
                )
                cursor.execute(
                    "INSERT INTO audit_logs (nickname, action, source_ip) "
                    "VALUES (%s, 'login', %s)",
                    (nickname, source_ip),
                )
            connection.commit()
        except pymysql.err.IntegrityError as exc:
            if connection is not None and connection.open:
                connection.rollback()
            if exc.args and exc.args[0] == 1062:
                raise NicknameTaken(nickname) from exc
            raise StorageUnavailable("MySQL 账号写入失败") from exc
        except (pymysql.MySQLError, RuntimeError) as exc:
            if connection is not None and connection.open:
                connection.rollback()
            raise StorageUnavailable("MySQL 不可用或配置不完整") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()

    def record_audit(self, nickname, action, source_ip):
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO audit_logs (nickname, action, source_ip) "
                    "VALUES (%s, %s, %s)",
                    (nickname, action, source_ip),
                )
            connection.commit()
        except (pymysql.MySQLError, RuntimeError) as exc:
            if connection is not None and connection.open:
                connection.rollback()
            raise StorageUnavailable("MySQL 审计写入失败") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()

    def archive_messages(self, messages):
        if not messages:
            return 0
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT IGNORE INTO messages "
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
                inserted = cursor.rowcount
            connection.commit()
            return inserted
        except (pymysql.MySQLError, RuntimeError) as exc:
            if connection is not None and connection.open:
                connection.rollback()
            raise StorageUnavailable("MySQL 消息归档失败") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()

    def latest_messages(self, limit):
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id, idempotency_key, nickname, content, sent_at "
                    "FROM messages ORDER BY id DESC LIMIT %s",
                    (limit,),
                )
                rows = cursor.fetchall()
            return [_message_from_row(row) for row in rows]
        except (pymysql.MySQLError, RuntimeError) as exc:
            raise StorageUnavailable("MySQL 历史消息读取失败") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()

    def history_messages(self, before_id, limit):
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                if before_id is None:
                    cursor.execute(
                        "SELECT id, idempotency_key, nickname, content, sent_at "
                        "FROM messages ORDER BY id DESC LIMIT %s",
                        (limit + 1,),
                    )
                else:
                    cursor.execute(
                        "SELECT id, idempotency_key, nickname, content, sent_at "
                        "FROM messages WHERE id < %s ORDER BY id DESC LIMIT %s",
                        (before_id, limit + 1),
                    )
                rows = cursor.fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            return [_message_from_row(row) for row in rows], has_more
        except (pymysql.MySQLError, RuntimeError) as exc:
            raise StorageUnavailable("MySQL 历史分页读取失败") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()

    def message_count(self, nickname=None):
        connection = None
        try:
            connection = self.storage.connect()
            with connection.cursor() as cursor:
                if nickname is None:
                    cursor.execute("SELECT COUNT(*) FROM messages")
                else:
                    cursor.execute(
                        "SELECT COUNT(*) FROM messages WHERE nickname = %s",
                        (nickname,),
                    )
                return int(cursor.fetchone()[0])
        except (pymysql.MySQLError, RuntimeError) as exc:
            raise StorageUnavailable("MySQL 消息计数失败") from exc
        finally:
            if connection is not None and connection.open:
                connection.close()


class AuthService:
    def __init__(self, realtime, persistent):
        self.realtime = realtime
        self.persistent = persistent

    def login(self, nickname, source_ip):
        nickname = (nickname or "").strip()
        if not 1 <= len(nickname) <= 32:
            raise InvalidNickname("昵称长度必须为 1–32 个字符")

        if not self.realtime.reserve_nickname(nickname):
            raise NicknameTaken(nickname)

        try:
            self.persistent.register_account(nickname, source_ip)
        except NicknameTaken:
            raise
        except StorageUnavailable:
            self.realtime.release_nickname(nickname)
            raise

        return self.realtime.create_session(nickname)

    def current_nickname(self, token):
        return self.realtime.current_nickname(token)

    def revoke_session(self, token):
        return self.realtime.revoke_session(token)


class ChatService:
    def __init__(self, realtime, persistent, config):
        self.realtime = realtime
        self.persistent = persistent
        self.config = config

    def read_recent(self, limit):
        messages = self.realtime.hot_messages(limit)
        if not messages:
            self._backfill_hot_window()
            messages = self.realtime.hot_messages(limit)
        return self._decorate(list(reversed(messages)))

    def read_history(self, before_id, limit):
        rows, has_more = self.persistent.history_messages(before_id, limit)
        next_before = rows[-1]["id"] if rows else None
        return {
            "messages": self._decorate(rows),
            "has_more": has_more,
            "next_before": next_before,
        }

    def read_recent_desc(self, limit):
        return list(reversed(self.read_recent(limit)))

    def read_since(self, after_key, limit=200, fallback=50):
        messages = self.read_recent_desc(limit)
        if not messages:
            return []
        if not after_key:
            return list(reversed(messages[:20]))
        keys = [message["idempotency_key"] for message in messages]
        if after_key in keys:
            newer = messages[: keys.index(after_key)]
        else:
            newer = messages[:fallback]
        return list(reversed(newer))

    def _backfill_hot_window(self):
        if not self.realtime.acquire_backfill_lock():
            return
        try:
            if self.realtime.hot_length() > 0:
                return
            rows = self.persistent.latest_messages(self.config.MESSAGE_HOT_WINDOW)
            if not rows:
                return
            self.realtime.restore_hot_window(rows)
        finally:
            self.realtime.release_backfill_lock()

    def send(self, nickname, content):
        if not content or not content.strip():
            raise EmptyMessage("消息内容不能为空")
        if len(content) > self.config.MESSAGE_MAX_LENGTH:
            raise MessageTooLong(
                f"单条消息不能超过 {self.config.MESSAGE_MAX_LENGTH} 字"
            )
        message = {
            "idempotency_key": str(uuid.uuid4()),
            "nickname": nickname,
            "content": content,
            "sent_at": datetime.now().isoformat(sep=" ", timespec="microseconds"),
        }
        self.realtime.push_message(
            message,
            self.config.MESSAGE_HOT_WINDOW,
            self.config.DEDUP_WINDOW_SECONDS,
        )
        return self._decorate([message])[0]

    def touch_online(self, nickname):
        self.realtime.touch_online(nickname)

    def online_snapshot(self):
        return self.realtime.online_snapshot(self.config.ONLINE_TIMEOUT_SECONDS)

    def logout(self, nickname, source_ip):
        self.realtime.remove_online(nickname)
        self.persistent.record_audit(nickname, "logout", source_ip)

    @staticmethod
    def _decorate(messages):
        decorated = []
        for message in messages:
            item = dict(message)
            item["display_time"] = _display_time(message["sent_at"])
            decorated.append(item)
        return decorated


def build_auth_service(config):
    realtime = RealtimeService(RedisStorage(config), config.SESSION_TTL_SECONDS)
    persistent = PersistentService(MySQLStorage(config))
    return AuthService(realtime, persistent)


def build_chat_service(config):
    realtime = RealtimeService(RedisStorage(config), config.SESSION_TTL_SECONDS)
    persistent = PersistentService(MySQLStorage(config))
    return ChatService(realtime, persistent, config)
