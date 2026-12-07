import secrets

import pymysql
import redis

from .storage import MySQLStorage, RedisStorage


class InvalidNickname(Exception):
    pass


class NicknameTaken(Exception):
    pass


class StorageUnavailable(Exception):
    pass


class RealtimeService:
    _REFRESH_SESSION_SCRIPT = """
local nickname = redis.call('GET', KEYS[1])
if nickname then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return nickname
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


def build_auth_service(config):
    realtime = RealtimeService(RedisStorage(config), config.SESSION_TTL_SECONDS)
    persistent = PersistentService(MySQLStorage(config))
    return AuthService(realtime, persistent)
