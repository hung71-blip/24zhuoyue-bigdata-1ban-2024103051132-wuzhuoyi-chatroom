import re

from .config import Config, ROOT_DIR
from .storage import MySQLStorage, RedisStorage


def main():
    database = Config.MYSQL_DATABASE
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        raise SystemExit("MYSQL_DATABASE 只能包含字母、数字和下划线")

    sql_path = ROOT_DIR / "sql" / "001_init.sql"
    sql = sql_path.read_text(encoding="utf-8").replace(
        "`redis_chatroom`", f"`{database}`"
    )
    mysql = MySQLStorage(Config)
    connection = mysql.connect(include_database=False)
    try:
        with connection.cursor() as cursor:
            for statement in sql.split(";"):
                if statement.strip():
                    cursor.execute(statement)
        connection.commit()
    finally:
        connection.close()

    connection = mysql.connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            tables = sorted(row[0] for row in cursor.fetchall())
    finally:
        connection.close()

    redis_storage = RedisStorage(Config)
    ping = redis_storage.client.ping()
    print(f"MySQL 初始化通过：database={database}, tables={', '.join(tables)}")
    print(f"Redis 初始化通过：PING={ping}, key_prefix={Config.REDIS_PREFIX}")


if __name__ == "__main__":
    main()
