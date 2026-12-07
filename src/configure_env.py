from getpass import getpass

import pymysql
from dotenv import set_key

from .config import ROOT_DIR


def main():
    username = input("MySQL 用户名: ").strip()
    password = getpass("MySQL 密码（输入时不回显）: ")
    if not username:
        raise SystemExit("用户名不能为空")

    try:
        connection = pymysql.connect(
            host="127.0.0.1",
            port=3306,
            user=username,
            password=password,
            charset="utf8mb4",
            connect_timeout=5,
            read_timeout=5,
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                version = cursor.fetchone()[0]
        finally:
            connection.close()
    except pymysql.MySQLError as exc:
        raise SystemExit(f"MySQL 登录失败：{exc}") from exc

    values = {
        "MYSQL_HOST": "127.0.0.1",
        "MYSQL_PORT": "3306",
        "MYSQL_DATABASE": "redis_chatroom",
        "MYSQL_USER": username,
        "MYSQL_PASSWORD": password,
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": "6379",
        "REDIS_DB": "0",
        "REDIS_PREFIX": "redis_chatroom:",
        "SESSION_COOKIE_NAME": "chatroom_session",
        "SESSION_TTL_SECONDS": "1800",
        "SESSION_COOKIE_SECURE": "false",
    }
    env_path = ROOT_DIR / ".env"
    for key, value in values.items():
        set_key(str(env_path), key, value, quote_mode="always")
    print(f"MySQL 登录验证通过，服务端版本：{version}")
    print("凭据已保存到本地 .env；该文件已被 .gitignore 忽略。")


if __name__ == "__main__":
    main()
