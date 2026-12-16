
import queue
import threading
import itertools
import hmac
from datetime import datetime, timezone

from flask import Flask, request, jsonify, session, redirect

# ==================================================
# CONFIG — ВСЁ НАСТРАИВАЕТСЯ ЗДЕСЬ
# ==================================================

PANEL_PASSWORD = "CHANGE_MY_PANEL_PASSWORD"
WORKER_TOKEN = "CHANGE_MY_WORKER_SECRET"
FLASK_SECRET = "CHANGE_MY_FLASK_SECRET"

PORT = 10000
MAX_ACTIVE_TASKS = 100
MAX_HISTORY = 100

# ==================================================
# SERVER
# ==================================================

app = Flask(__name__)
app.secret_key = FLASK_SECRET
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

TASK_QUEUE = queue.Queue()
TASKS = {}
TASK_IDS = itertools.count(1)

LOCK = threading.Lock()
WORKER_LAST_SEEN = None


def now():
    return datetime.now(timezone.utc).isoformat()


def logged():
    return session.get("logged") is True


def worker_auth():
    supplied = request.headers.get("X-Worker-Token", "")
    return hmac.compare_digest(supplied, WORKER_TOKEN)


def trim_history():
    completed = [
        task_id for task_id, task in TASKS.items()
        if task["status"] in ("done", "error", "timeout")
    ]

    while len(TASKS) > MAX_HISTORY and completed:
        oldest = completed.pop(0)
        TASKS.pop(oldest, None)


# ==================================================
# LOGIN
# ==================================================

@app.route("/", methods=["GET"])
def home():
    if not logged():
        return LOGIN_PAGE

    return PANEL_PAGE


@app.post("/login")
def login():
    password = request.form.get("password", "")

    if hmac.compare_digest(password, PANEL_PASSWORD):
        session["logged"] = True
        return redirect("/")

    return "Wrong password", 401


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")


# ==================================================
# PANEL API
# ==================================================

@app.get("/api/status")
def api_status():
    if not logged():
        return jsonify(error="Unauthorized"), 401

    with LOCK:
        tasks = [dict(t) for t in TASKS.values()]
        last_seen = WORKER_LAST_SEEN

    online = False

    if last_seen:
        age = (
            datetime.now(timezone.utc) - last_seen
        ).total_seconds()

        online = age < 15

    return jsonify({
        "online": online,
        "tasks": tasks[::-1]
    })


@app.post("/api/submit")
def api_submit():
    if not logged():
        return jsonify(error="Unauthorized"), 401

    data = request.get_json(silent=True) or {}
    command = str(data.get("command", "")).strip()

    if not command:
        return jsonify(error="Empty command"), 400

    if len(command) > 10000:
        return jsonify(error="Command too long"), 400

    with LOCK:
        active = sum(
            1 for task in TASKS.values()
            if task["status"] in ("pending", "running")
        )

        if active >= MAX_ACTIVE_TASKS:
            return jsonify(error="Task queue is full"), 429

        task_id = next(TASK_IDS)

        task = {
            "id": task_id,
            "command": command,
            "status": "pending",
            "output": "",
            "created": now()
        }

        TASKS[task_id] = task
        TASK_QUEUE.put(task_id)
        trim_history()

    return jsonify({
        "ok": True,
        "id": task_id
    })


# ==================================================
# WORKER API
# ==================================================

@app.get("/worker/next")
def worker_next():
    global WORKER_LAST_SEEN

    if not worker_auth():
        return jsonify(error="Unauthorized"), 401

    with LOCK:
        WORKER_LAST_SEEN = datetime.now(timezone.utc)

    while True:
        try:
            task_id = TASK_QUEUE.get_nowait()
        except queue.Empty:
            return jsonify(task=None)

        with LOCK:
            task = TASKS.get(task_id)

            if task is None or task["status"] != "pending":
                continue

            task["status"] = "running"
            task["started"] = now()

            return jsonify({
                "task": {
                    "id": task_id,
                    "command": task["command"]
                }
            })


@app.post("/worker/result")
def worker_result():
    global WORKER_LAST_SEEN

    if not worker_auth():
        return jsonify(error="Unauthorized"), 401

    data = request.get_json(silent=True) or {}

    try:
        task_id = int(data.get("id"))
    except (ValueError, TypeError):
        return jsonify(error="Invalid ID"), 400

    status = data.get("status")

    if status not in ("done", "error", "timeout"):
        return jsonify(error="Invalid status"), 400

    output = str(data.get("output", ""))[:100000]

    with LOCK:
        task = TASKS.get(task_id)

        if not task or task["status"] != "running":
            return jsonify(error="Task not found"), 404

        task["status"] = status
        task["output"] = output
        task["updated"] = now()

        WORKER_LAST_SEEN = datetime.now(timezone.utc)

        trim_history()

    return jsonify(ok=True)


# ==================================================
# HTML — LOGIN
# ==================================================

LOGIN_PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Colab Control Login</title>
<style>
body {
    background:#0b1020;
    color:white;
    font-family:Arial;
    padding:30px;
}
input,button {
    padding:14px;
    width:100%;
    box-sizing:border-box;
    margin:8px 0;
    border-radius:8px;
    border:0;
}
input {background:#26344f;color:white;}
button {background:#3978ed;color:white;}
</style>
</head>
<body>
<h2>COLAB CONTROL</h2>
<form method="POST" action="/login">
<input name="password" type="password" placeholder="Panel password">
<button type="submit">LOGIN</button>
</form>
</body>
</html>
"""


# ==================================================
# HTML — CONTROL PANEL
# ==================================================

PANEL_PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Colab Remote Control</title>
<style>
* {box-sizing:border-box}
body {
    background:#0b1020;
    color:#e8edff;
    font-family:Arial;
    padding:18px;
    margin:0;
}
main {max-width:1000px;margin:auto}
.card {
    background:#151f35;
    border:1px solid #293958;
    padding:18px;
    border-radius:14px;
    margin:15px 0;
}
textarea {
    width:100%;
    height:120px;
    background:#26344f;
    color:white;
    padding:13px;
    border:0;
    border-radius:8px;
    font-family:monospace;
}
button {
    background:#3978ed;
    color:white;
    border:0;
    padding:12px 18px;
    border-radius:8px;
    cursor:pointer;
    margin:6px 0;
}
pre {
    white-space:pre-wrap;
    overflow-wrap:anywhere;
    background:#080d18;
    padding:12px;
    border-radius:8px;
}
.status {font-weight:bold}
.task {
    border-top:1px solid #293958;
    padding:12px 0;
}
</style>
</head>
<body>
<main>

<h1>COLAB CONTROL</h1>

<div class="card">
    <h3>Worker status</h3>
    <div id="worker" class="status">Checking...</div>
    <button onclick="refresh()">REFRESH</button>
    <form method="POST" action="/logout">
        <button>LOGOUT</button>
    </form>
</div>

<div class="card">
    <h3>Terminal</h3>
    <textarea id="command"
        placeholder="Enter Linux command..."></textarea>
    <button onclick="sendCommand()">EXECUTE</button>
    <p id="message"></p>
</div>

<div class="card">
    <h3>Task history</h3>
    <div id="tasks"></div>
</div>

</main>

<script>
async function sendCommand() {
    const command =
        document.getElementById("command").value;

    if (!command.trim()) return;

    const response = await fetch("/api/submit", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({command})
    });

    const data = await response.json();

    document.getElementById("message").textContent =
        data.error || ("Task #" + data.id + " submitted");

    refresh();
}

async function refresh() {
    try {
        const response = await fetch("/api/status");

        if (response.status === 401) {
            location.reload();
            return;
        }

        const data = await response.json();

        document.getElementById("worker").textContent =
            data.online ? "ONLINE" : "OFFLINE";

        const container =
            document.getElementById("tasks");

        container.replaceChildren();

        for (const task of data.tasks) {
            const item = document.createElement("div");
            item.className = "task";

            const title = document.createElement("b");
            title.textContent =
                "#" + task.id + " — " + task.status;

            const command = document.createElement("pre");
            command.textContent = "$ " + task.command;

            const output = document.createElement("pre");
            output.textContent =
                task.output || "Waiting for result...";

            item.append(title, command, output);
            container.append(item);
        }

    } catch (error) {
        document.getElementById("worker").textContent =
            "CONNECTION ERROR";
    }
}

refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


# ==================================================
# START
# ==================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=PORT,
        threaded=True
    )
