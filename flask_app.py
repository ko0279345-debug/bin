import datetime
from flask import Flask, jsonify

flask_app = Flask(__name__)
START_TIME = datetime.datetime.now()


@flask_app.route("/")
@flask_app.route("/health")
def health_check():
    uptime = str(datetime.datetime.now() - START_TIME).split(".")[0]
    return jsonify(
        {
            "status": "awake",
            "service": "flow-bin-bot",
            "uptime": uptime,
        }
    ), 200
