import json
import re
import uuid

from src.app import create_app
from src.config import Config
from tests.support import (
    check,
    login,
    mysql_connection,
    mysql_scalar,
    redis_client,
    start_archiver,
    stop_archiver,
    wait_until,
)


def parse_ids(html):
    return [int(value) for value in re.findall(r'data-message-id="(\d+)"', html)]


def fetch_rows(sql, args):
    connection = mysql_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, args)
            return cursor.fetchall()
    finally:
        connection.close()


def main():
    app = create_app()
    app.config.update(TESTING=True)
    client, prefix = redis_client()
    hot_key = f"{prefix}messages:hot"
    pending_key = f"{prefix}messages:pending"

    run_id = uuid.uuid4().hex[:8]
    nickname = f"test_hist_{run_id}"

    archiver = start_archiver()
    try:
        wait_until(
            lambda: client.llen(pending_key) == 0,
            15,
            "归档程序启动并清空积压",
        )
        sender = app.test_client()
        login(sender, nickname)

        contents = [f"HIST-{run_id}-{index:03d}" for index in range(300)]
        for content in contents:
            response = sender.post("/messages", data={"content": content})
            check(response.status_code == 303, f"消息发送失败：{response.status_code}")

        hot_length = client.llen(hot_key)
        check(
            hot_length == Config.MESSAGE_HOT_WINDOW,
            f"发送 300 条后热窗口应为 200，实际 {hot_length}",
        )
        hot_contents = [
            json.loads(item)["content"] for item in client.lrange(hot_key, 0, -1)
        ]
        check(contents[0] not in hot_contents, "最早消息不应仍在热窗口")
        check(contents[-1] in hot_contents, "最新消息应在热窗口")
        print(
            f"[PASS] F7 热窗口：发送 300 条后长度={hot_length}，"
            f"最早 {contents[0]} 已移出热窗口，最新消息仍在"
        )

        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
            )
            == 300,
            20,
            "300 条历史消息归档完成",
        )
        mysql_count = mysql_scalar(
            "SELECT COUNT(*) FROM messages WHERE nickname = %s", (nickname,)
        )
        check(mysql_count == 300, f"入库数应为 300，实际 {mysql_count}")
        print("[PASS] F7 对账：本批发送 300 条，MySQL 入库 300 条，差异 0")

        page = sender.get("/chatroom")
        check(page.status_code == 200, "聊天室页面不可用")
        chatroom_html = page.get_data(as_text=True)
        check(chatroom_html.count('class="message"') == 20, "聊天室首屏不是 20 条")
        check(contents[-1] in chatroom_html, "首屏缺少最新消息")

        baseline_ids = [
            row[0]
            for row in fetch_rows(
                "SELECT id FROM messages ORDER BY id DESC LIMIT 60", ()
            )
        ]
        first_page = sender.get("/history")
        check(first_page.status_code == 200, "历史第一页不可用")
        page1_ids = parse_ids(first_page.get_data(as_text=True))
        check(len(page1_ids) == 20, f"历史第一页应为 20 条，实际 {len(page1_ids)}")
        check(page1_ids == baseline_ids[:20], "历史第一页顺序与 MySQL 不一致")

        for offset in range(5):
            response = sender.post(
                "/messages", data={"content": f"STABLE-{run_id}-{offset}"}
            )
            check(response.status_code == 303, "翻页期间新消息发送失败")
        wait_until(
            lambda: mysql_scalar(
                "SELECT COUNT(*) FROM messages WHERE content LIKE %s",
                (f"STABLE-{run_id}-%",),
            )
            == 5,
            10,
            "翻页期间新消息完成归档",
        )

        page2_ids = parse_ids(
            sender.get(f"/history?before={min(page1_ids)}").get_data(as_text=True)
        )
        page3_ids = parse_ids(
            sender.get(f"/history?before={min(page2_ids)}").get_data(as_text=True)
        )
        combined = page1_ids + page2_ids + page3_ids
        check(len(page2_ids) == 20 and len(page3_ids) == 20, "连续翻页条数不足")
        check(len(combined) == len(set(combined)), "连续 3 页存在重复消息")
        check(combined == baseline_ids, "翻页期间写入新消息后结果不稳定")
        print(
            "[PASS] F6 连续 3 页：60 条无重复、无缺失，"
            "翻页期间写入 5 条新消息后仍与基线完全一致"
        )

        seen = []
        before = None
        pages = 0
        found_early = False
        while True:
            url = "/history" if before is None else f"/history?before={before}"
            response = sender.get(url)
            check(response.status_code == 200, "历史分页请求失败")
            html = response.get_data(as_text=True)
            ids = parse_ids(html)
            seen.extend(ids)
            pages += 1
            if contents[0] in html:
                found_early = True
            if "已到最早一页" in html:
                check("下一页" not in html, "最早页仍显示下一页链接")
                break
            check(ids, "中途出现空页但未提示最早页")
            before = min(ids)
            check(pages < 100, "历史分页未终止")

        total_rows = mysql_scalar("SELECT COUNT(*) FROM messages", ())
        check(len(seen) == len(set(seen)), "全量翻页存在重复")
        check(len(seen) == total_rows, f"分页总数 {len(seen)} 与 MySQL {total_rows} 不一致")
        check(found_early, f"历史页面未找到已移出热窗口的消息 {contents[0]}")
        print(
            f"[PASS] F6 最早页：共 {pages} 页/{total_rows} 条，无重无漏，"
            f"末页提示“已到最早一页”；历史页可查到 {contents[0]}"
        )

        print("ACCEPTANCE RESULT: F6/F7 历史分页与容量全部通过")
    finally:
        stop_archiver(archiver)


if __name__ == "__main__":
    main()
