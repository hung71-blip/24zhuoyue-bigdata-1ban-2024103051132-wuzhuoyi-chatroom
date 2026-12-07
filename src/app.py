from flask import Flask, redirect, render_template, request, url_for

from .config import Config
from .services import (
    InvalidNickname,
    NicknameTaken,
    StorageUnavailable,
    build_auth_service,
)


def create_app():
    app = Flask(__name__)
    auth_service = build_auth_service(Config)
    app.extensions["auth_service"] = auth_service

    @app.get("/")
    def index():
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            try:
                nickname = auth_service.current_nickname(
                    request.cookies.get(Config.SESSION_COOKIE_NAME)
                )
            except StorageUnavailable:
                return render_template(
                    "login.html", error="服务暂时不可用，请稍后重试。", nickname=""
                ), 503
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
            Config.SESSION_COOKIE_NAME,
            token,
            httponly=True,
            samesite="Lax",
            secure=Config.SESSION_COOKIE_SECURE,
        )
        return response

    @app.get("/chatroom")
    def chatroom():
        try:
            nickname = auth_service.current_nickname(
                request.cookies.get(Config.SESSION_COOKIE_NAME)
            )
        except StorageUnavailable:
            return render_template(
                "login.html", error="服务暂时不可用，请稍后重试。", nickname=""
            ), 503
        if not nickname:
            return redirect(url_for("login"))
        return render_template("chatroom.html", nickname=nickname)

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000)
