import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


class Config:
    MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
    MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
    MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "redis_chatroom")
    MYSQL_USER = os.getenv("MYSQL_USER")
    MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD")

    REDIS_HOST = os.getenv("REDIS_HOST", "127.0.0.1")
    REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
    REDIS_DB = int(os.getenv("REDIS_DB", "0"))
    REDIS_PREFIX = os.getenv("REDIS_PREFIX", "redis_chatroom:")

    SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "chatroom_session")
    SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "1800"))
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"

    MESSAGE_HOT_WINDOW = int(os.getenv("MESSAGE_HOT_WINDOW", "200"))
    MESSAGE_PAGE_SIZE = int(os.getenv("MESSAGE_PAGE_SIZE", "20"))
    MESSAGE_MAX_LENGTH = int(os.getenv("MESSAGE_MAX_LENGTH", "500"))
    DEDUP_WINDOW_SECONDS = int(os.getenv("DEDUP_WINDOW_SECONDS", "120"))
    ONLINE_TIMEOUT_SECONDS = int(os.getenv("ONLINE_TIMEOUT_SECONDS", "600"))
    ARCHIVE_BATCH_SIZE = int(os.getenv("ARCHIVE_BATCH_SIZE", "100"))
    ARCHIVE_INTERVAL_SECONDS = float(os.getenv("ARCHIVE_INTERVAL_SECONDS", "0.5"))

    @classmethod
    def mysql_settings(cls, include_database=True):
        if not cls.MYSQL_USER or cls.MYSQL_PASSWORD is None:
            raise RuntimeError("MySQL 凭据未配置，请先运行 python -m src.configure_env")
        settings = {
            "host": cls.MYSQL_HOST,
            "port": cls.MYSQL_PORT,
            "user": cls.MYSQL_USER,
            "password": cls.MYSQL_PASSWORD,
            "charset": "utf8mb4",
            "connect_timeout": 5,
            "read_timeout": 5,
            "write_timeout": 5,
        }
        if include_database:
            settings["database"] = cls.MYSQL_DATABASE
        return settings
