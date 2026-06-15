import os
from flask import Flask, jsonify, render_template


def short_action_label(action_taken: str):
    if not action_taken:
        return "—"

    text = str(action_taken).strip()

    # remove extra log part
    if "|" in text:
        text = text.split("|")[0].strip()

    # make command style
    if text == "NO_SHUTDOWN":
        return "no shutdown"

    if text == "RESTART_SERVICE":
        return "restart service"

    if text == "ESCALATE":
        return "manual check required"

    return text.lower()


def short_detail_label(detail: str):
    if not detail:
        return "—"

    text = str(detail).lower()

    if "administratively down" in text:
        return "Interface is administratively down"

    if "protocol=down" in text:
        return "Interface protocol is down"

    if "authentication failed" in text:
        return "SSH authentication failed"

    if "service down" in text:
        return "Service is not running"

    return detail


def create_app(store):

    base_dir = os.path.dirname(os.path.abspath(__file__))
    template_dir = os.path.join(base_dir, "templates")
    static_dir = os.path.join(base_dir, "static")

    app = Flask(
        __name__,
        template_folder=template_dir,
        static_folder=static_dir,
    )

    @app.route("/")
    def dashboard():
        return render_template("dashboard.html")

    @app.route("/api/status")
    def api_status():
        return jsonify(store.get_status())

    @app.route("/api/active")
    def api_active():
        active = store.get_active()
        output = {}

        for key, event in active.items():
            output[key] = {
                "fault_type": event.fault_type,
                "target": event.target,
                "down_ts": str(event.down_ts),
                "retries": event.retries,
                "action_taken": short_action_label(event.action_taken),
            }

        return jsonify(output)

    @app.route("/api/history")
    def api_history():
        history = store.get_history()
        output = []

        for event in history[-200:]:
            output.append({
                "fault_type": event.fault_type,
                "target": event.target,
                "down_ts": str(event.down_ts),
                "recover_ts": str(event.recover_ts),
                "downtime_s": event.downtime_seconds(),
                "action_taken": short_action_label(event.action_taken),
                "success": event.success,
            })

        return jsonify(output)

    return app