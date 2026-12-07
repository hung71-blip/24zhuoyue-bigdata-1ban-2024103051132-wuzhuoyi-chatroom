import pymysql
import redis


class RedisStorage:
    def __init__(self, config):
        self.prefix = config.REDIS_PREFIX
        self.client = redis.Redis(
            host=config.REDIS_HOST,
            port=config.REDIS_PORT,
            db=config.REDIS_DB,
            decode_responses=True,
            protocol=2,
            socket_connect_timeout=3,
            socket_timeout=3,
        )

    def key(self, suffix):
        return f"{self.prefix}{suffix}"


class MySQLStorage:
    def __init__(self, config):
        self.config = config

    def connect(self, include_database=True):
        return pymysql.connect(
            **self.config.mysql_settings(include_database=include_database),
            autocommit=False,
        )
