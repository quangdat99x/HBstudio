"""API cục bộ + phục vụ giao diện web cho manager."""
import logging

from flask import Flask, jsonify, request, send_from_directory

from . import telegram
from .config import ROOT

WEB_DIR = ROOT / "web"


def create_app(mgr):
    app = Flask(__name__, static_folder=None)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    @app.get("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.get("/api/state")
    def state():
        if request.args.get("refresh"):
            mgr.profiles(force=True)
        try:
            return jsonify(mgr.view())
        except RuntimeError:  # trạng thái đang được luồng theo dõi cập nhật, lần hỏi sau sẽ có
            return jsonify({"retry": True}), 503

    def _ids():
        ids = (request.get_json(silent=True) or {}).get("ids") or []
        return [str(i) for i in ids][:200]

    @app.post("/api/watch")
    def watch():
        mode = (request.get_json(silent=True) or {}).get("mode")
        if mode not in ("watch", "scan"):
            return jsonify({"ok": False, "error": "mode không hợp lệ"}), 400
        return jsonify({"ok": True, "started": mgr.start(_ids(), mode)})

    @app.post("/api/stop")
    def stop():
        mgr.stop(_ids())
        return jsonify({"ok": True})

    @app.post("/api/settings")
    def settings():
        try:
            mgr.update_settings(request.get_json(silent=True) or {})
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Giá trị cài đặt không hợp lệ"}), 400
        return jsonify({"ok": True, "settings": mgr.settings_view()})

    @app.post("/api/telegram/test")
    def telegram_test():
        ok, err = telegram.send(mgr.cfg_snapshot(), "✅ Canh Bản Quyền: kết nối Telegram hoạt động.")
        return jsonify({"ok": ok, "error": err})

    return app
