
import os
import queue
import threading
import itertools
import hmac
from datetime import datetime, timezone

from flask import Flask, request, jsonify, session, redirect

app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET"]

PASSWORD = os.environ["PANEL_PASSWORD"]
TOKEN = os.environ["WORKER_TOKEN"]

TASK_QUEUE = queue.Queue()
TASKS = {}
IDS = itertools.count(1)
LOCK = threading.Lock()
WORKER_LAST_SEEN = None
MAX_TASKS = 100

def now():
    return datetime.now(timezone.utc).isoformat()

def logged():
    return session.get("logged") is True

def worker_auth():
    value = request.headers.get("X-Worker-Token", "")
    return hmac.compare_digest(value, TOKEN)

def trim_tasks():
    while len(TASKS) > MAX_TASKS:
        oldest = next(iter(TASKS))
        if TASKS[oldest]["status"] in ("pending", "running"):
            break
        del TASKS[oldest]

@app.get("/")
def home():
    if not logged():
        return """
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <body style="background:#0b1020;color:white;font:18px Arial;padding:25px">
        <h2>COLAB CONTROL</h2>
        <form method="post" action="/login">
        <input name="password" type="password" placeholder="Пароль"
        style="padding:14px;width:90%">
        <button style="padding:14px">Войти</button>
        </form></body>
        """

    return PAGE

@app.post("/login")
def login():
    password = request.form.get("password", "")
    if hmac.compare_digest(password, PASSWORD):
        session["logged"] = True
        return redirect("/")
    return "Неверный пароль", 401

@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")

@app.get("/api/status")
def api_status():
    if not logged():
        return jsonify(error="Unauthorized"), 401

    with LOCK:
        tasks = list(TASKS.values())
        last_seen = WORKER_LAST_SEEN

    online = False
    if last_seen:
        age = (
            datetime.now(timezone.utc) - last_seen
        ).total_seconds()
        online = age < 15

    return jsonify(
        online=online,
        tasks=tasks[::-1]
    )

@app.post("/api/submit")
def api_submit():
    if not logged():
        return jsonify(error="Unauthorized"), 401

    data = request.get_json(silent=True) or {}
    command = str(data.get("command", "")).strip()

    if not command:
        return jsonify(error="Пустая команда"), 400

    if len(command) > 10000:
        return jsonify(error="Команда слишком длинная"), 400

    with LOCK:
        task_id = next(IDS)

        task = {
            "id": task_id,
            "command": command,
            "status": "pending",
            "output": "",
            "created": now()
        }

        TASKS[task_id] = task
        TASK_QUEUE.put(task_id)
        trim_tasks()

    return jsonify(id=task_id)

@app.get("/worker/next")
def worker_next():
    global WORKER_LAST_SEEN

    if not worker_auth():
        return jsonify(error="Unauthorized"), 401

    with LOCK:
        WORKER_LAST_SEEN = datetime.now(timezone.utc)

    try:
        task_id = TASK_QUEUE.get_nowait()
    except queue.Empty:
        return jsonify(task=None)

    with LOCK:
        task = TASKS.get(task_id)

        if not task or task["status"] != "pending":
            return jsonify(task=None)

        task["status"] = "running"

        return jsonify(task={
            "id": task_id,
            "command": task["command"]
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
        trim_tasks()

    return jsonify(ok=True)

PAGE = """
<!doctype html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Colab Control</title>
<style>
body{background:#0b1020;color:#e8edff;font:15px Arial;padding:18px}
main{max-width:950px;margin:auto}
.card{background:#151f35;border:1px solid #293958;padding:18px;border-radius:14px;margin:15px 0}
textarea{width:100%;height:110px;background:#26344f;color:white;padding:12px;box-sizing:border-box;border-radius:8px}
button{background:#3978ed;color:white;border:0;padding:12px;border-radius:8px;margin:7px 0;cursor:pointer}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#080d18;padding:12px;border-radius:8px}
small{color:#9eacc5}
</style>
</head>
<body>
<main>
<h1>COLAB CONTROL</h1>
<div class="card">
<b>Worker:</b> <span id="worker">Проверка...</span>
<button onclick="refresh()">Обновить</button>
<form method="post" action="/logout">
<button>Выйти</button>
</form>
</div>
<div class="card">
<h3>Терминал</h3>
<textarea id="cmd" placeholder="Введи Linux-команду..."></textarea>
<button onclick="send()">Выполнить</button>
<p id="message"></p>
</div>
<div class="card">
<h3>История заданий</h3>
<div id="tasks"></div>
</div>
</main>
<script>
async function send(){
 const command=document.getElementById('cmd').value;
 if(!command.trim())return;
 const r=await fetch('/api/submit',{
  method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({command})
 });
 const d=await r.json();
 document.getElementById('message').textContent=
  d.error || ('Задание #'+d.id+' отправлено');
 refresh();
}
async function refresh(){
 const r=await fetch('/api/status');
 if(r.status===401){location.reload();return}
 const d=await r.json();
 document.getElementById('worker').textContent=
  d.online?'🟢 Онлайн':'🔴 Не отвечает';
 const container=document.getElementById('tasks');
 container.replaceChildren();
 for(const t of d.tasks){
  const card=document.createElement('div');
  const heading=document.createElement('b');
  heading.textContent='#'+t.id+' — '+t.status;
  const command=document.createElement('pre');
  command.textContent=t.command;
  const output=document.createElement('pre');
  output.textContent=t.output||'Ожидание результата...';
  card.append(heading,command,output);
  container.append(card);
 }
}
refresh();
setInterval(refresh,3000);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000))
    )
