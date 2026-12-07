import json
import os
import time

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    stream_with_context,
    url_for,
)

from .config import Config
from .services import (
    DuplicateMessage,
    EmptyMessage,
    InvalidNickname,
    MessageTooLong,
    NicknameTaken,
    StorageUnavailable,
    build_auth_service,
    build_chat_service,
)

# SSE 推送循环每 0.5 秒轮询一次，每 10 次（约 5 秒）复核一次会话是否仍然有效，
# 既能把"已登出/已过期仍收到消息"的窗口压到 5 秒内，也不会给 Redis 增加明显压力。
SESSION_CHECK_EVERY_TICKS = 10


def create_app(app_config=Config):
    app = Flask(__name__)
    auth_service = build_auth_service(app_config)
    chat_service = build_chat_service(app_config)
    app.extensions["app_config"] = app_config
    app.extensions["auth_service"] = auth_service
    app.extensions["chat_service"] = chat_service

    def session_token():
        return request.cookies.get(app_config.SESSION_COOKIE_NAME)

    def current_nickname():
        return auth_service.current_nickname(session_token())

    def chatroom_context(nickname, error=None):
        chat_service.touch_online(nickname)
        messages = chat_service.read_recent(app_config.MESSAGE_PAGE_SIZE)
        online = chat_service.online_snapshot()
        return {
            "nickname": nickname,
            "messages": messages,
            "error": error,
            "online_count": online["count"],
            "online_nicknames": online["nicknames"],
            "max_length": app_config.MESSAGE_MAX_LENGTH,
        }

    def render_chatroom(nickname, error=None, status=200):
        return render_template("chatroom.html", **chatroom_context(nickname, error)), status

    def unavailable_login(message="服务暂时不可用，请稍后重试。"):
        return render_template("login.html", error=message, nickname=""), 503

    @app.get("/")
    def index():
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            try:
                nickname = current_nickname()
            except StorageUnavailable:
                return unavailable_login()
            if nickname:
                return redirect(url_for("chatroom"))
            return render_template("login.html", error=None, nickname="")

        nickname = request.form.get("nickname", "")
        try:
            token = auth_service.login(nickname, request.remote_addr or "unknown")
        except InvalidNickname:
            return render_template(
                "login.html",
                error="昵称长度必须为 1–32 个字符。",
                nickname=nickname,
            ), 400
        except NicknameTaken:
            return render_template(
                "login.html",
                error="该昵称已被使用，请换一个昵称。",
                nickname=nickname,
            ), 409
        except StorageUnavailable:
            return render_template(
                "login.html",
                error="服务暂时不可用，请稍后重试。",
                nickname=nickname,
            ), 503

        response = redirect(url_for("chatroom"), code=303)
        response.set_cookie(
            app_config.SESSION_COOKIE_NAME,
            token,
            httponly=True,
            samesite="Lax",
            secure=app_config.SESSION_COOKIE_SECURE,
        )
        return response

    @app.get("/chatroom")
    def chatroom():
        try:
            nickname = current_nickname()
        except StorageUnavailable:
            return unavailable_login()
        if not nickname:
            return redirect(url_for("login"))
        try:
            return render_chatroom(nickname)
        except StorageUnavailable:
            return unavailable_login()

    @app.get("/stream")
    def stream():
        token = session_token()
        try:
            nickname = auth_service.current_nickname(token)
        except StorageUnavailable:
            return Response("storage_unavailable", status=503)
        if not nickname:
            return Response("unauthorized", status=401)

        after_key = request.headers.get("Last-Event-ID") or request.args.get(
            "last_event_id", ""
        )

        def generate():
            current_key = after_key
            yield "retry: 1000\n: connected\n\n"
            ticks = 0
            while True:
                # 长连接建立后再复核会话：登出或会话过期后立即结束推送，
                # 否则已失效的会话仍能持续收到新消息，前端也会一直重连。
                ticks += 1
                if ticks % SESSION_CHECK_EVERY_TICKS == 1:
                    try:
                        alive = auth_service.current_nickname(token)
                    except StorageUnavailable:
                        yield "event: error\ndata: storage_unavailable\n\n"
                        alive = True
                    if not alive:
                        yield "event: session_expired\ndata: session_expired\n\n"
                        return
                try:
                    messages = chat_service.read_since(current_key)
                    for message in messages:
                        payload = {
                            "idempotency_key": message["idempotency_key"],
                            "nickname": message["nickname"],
                            "content": message["content"],
                            "sent_at": message["sent_at"],
                            "display_time": message["display_time"],
                        }
                        yield (
                            f"id: {message['idempotency_key']}\n"
                            f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        )
                        current_key = message["idempotency_key"]
                except StorageUnavailable:
                    yield "event: error\ndata: storage_unavailable\n\n"
                yield ": keepalive\n\n"
                time.sleep(0.5)

        response = Response(
            stream_with_context(generate()), mimetype="text/event-stream"
        )
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Accel-Buffering"] = "no"
        return response

    @app.get("/history")
    def history():
        try:
            nickname = current_nickname()
        except StorageUnavailable:
            return unavailable_login()
        if not nickname:
            return redirect(url_for("login"))

        before_id = request.args.get("before", type=int)
        try:
            page = chat_service.read_history(
                before_id, app_config.MESSAGE_PAGE_SIZE
            )
        except StorageUnavailable:
            return render_template(
                "history.html",
                nickname=nickname,
                messages=[],
                has_more=False,
                next_before=None,
                error="历史消息暂时不可用：MySQL 连接失败，最近消息、发送和在线状态仍可使用。",
                page_size=app_config.MESSAGE_PAGE_SIZE,
            ), 503

        return render_template(
            "history.html",
            nickname=nickname,
            messages=page["messages"],
            has_more=page["has_more"],
            next_before=page["next_before"],
            error=None,
            page_size=app_config.MESSAGE_PAGE_SIZE,
        )

    @app.post("/messages")
    def send_message():
        try:
            nickname = current_nickname()
        except StorageUnavailable:
            return unavailable_login()
        if not nickname:
            return redirect(url_for("login"))

        content = request.form.get("content", "")
        try:
            chat_service.send(nickname, content)
        except EmptyMessage:
            try:
                return render_chatroom(nickname, "消息内容不能为空。", 400)
            except StorageUnavailable:
                return unavailable_login()
        except MessageTooLong:
            try:
                return render_chatroom(
                    nickname,
                    f"单条消息不能超过 {app_config.MESSAGE_MAX_LENGTH} 字。",
                    400,
                )
            except StorageUnavailable:
                return unavailable_login()
        except DuplicateMessage as exc:
            try:
                return render_chatroom(
                    nickname,
                    f"重复内容已被拒绝，请 {exc.remaining_seconds} 秒后再试。",
                    429,
                )
            except StorageUnavailable:
                return unavailable_login()
        except StorageUnavailable:
            try:
                return render_chatroom(nickname, "服务暂时不可用，请稍后重试。", 503)
            except StorageUnavailable:
                return unavailable_login()

        return redirect(url_for("chatroom"), code=303)

    @app.post("/heartbeat")
    def heartbeat():
        try:
            nickname = current_nickname()
        except StorageUnavailable:
            return jsonify({"error": "storage_unavailable"}), 503
        if not nickname:
            return jsonify({"error": "unauthorized"}), 401
        try:
            chat_service.touch_online(nickname)
            online = chat_service.online_snapshot()
        except StorageUnavailable:
            return jsonify({"error": "storage_unavailable"}), 503
        return jsonify(
            {
                "nickname": nickname,
                "online_count": online["count"],
                "online_nicknames": online["nicknames"],
            }
        )

    @app.post("/logout")
    def logout():
        try:
            nickname = current_nickname()
        except StorageUnavailable:
            return unavailable_login()
        if not nickname:
            return redirect(url_for("login"))

        audit_failed = False
        try:
            chat_service.logout(nickname, request.remote_addr or "unknown")
        except StorageUnavailable:
            audit_failed = True
        auth_service.revoke_session(session_token())

        response = redirect(url_for("login"), code=303)
        response.delete_cookie(app_config.SESSION_COOKIE_NAME)
        if audit_failed:
            return response, 503
        return response

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")))
