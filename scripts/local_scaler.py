"""Dev-only sidecar for the local stack: set the number of `worker` containers from the console.

The API cannot run `docker compose`, so the Load test page asks this sidecar instead:

  GET  /workers               -> {"running": 2, "containers": 2}
  POST /workers {"workers": 4} -> adds or removes worker containers, waits until they answer

It does what `docker compose up --scale worker=N` does, through the Docker Engine API on the
mounted socket: a new replica is a copy of an existing worker container (same image, env,
command, labels and network aliases, next container number), and scaling down stops and
removes the highest-numbered ones. `docker compose ps` lists them as ordinary replicas, and the
nginx `workers` proxy picks them up within a second.

The Docker socket gives control of the local Docker engine, so this runs only in the local
compose stack, on its internal network, with no published port. Never deploy it.
"""

import http.client
import json
import os
import socket
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SOCKET = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
SERVICE = os.environ.get("SCALE_SERVICE", "worker")
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "8"))
PORT = int(os.environ.get("PORT", "8099"))


class UnixConnection(http.client.HTTPConnection):
    def __init__(self):
        super().__init__("localhost", timeout=60)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(60)
        self.sock.connect(SOCKET)


def docker(method: str, path: str, body: dict | None = None):
    conn = UnixConnection()
    payload = None if body is None else json.dumps(body)
    conn.request(method, path, payload, {"Content-Type": "application/json"})
    response = conn.getresponse()
    data = response.read()
    conn.close()
    if response.status >= 400 and response.status != 304:
        raise RuntimeError(f"docker {method} {path}: {response.status} {data[:200]!r}")
    return json.loads(data) if data else None


def project() -> str:
    me = docker("GET", f"/containers/{socket.gethostname()}/json")
    return me["Config"]["Labels"]["com.docker.compose.project"]


def replicas(name: str) -> list[dict]:
    filters = json.dumps(
        {
            "label": [
                f"com.docker.compose.project={name}",
                f"com.docker.compose.service={SERVICE}",
                "com.docker.compose.oneoff=False",
            ]
        }
    )
    rows = docker("GET", "/containers/json?all=1&filters=" + urllib.parse.quote(filters))
    return sorted(rows, key=lambda c: int(c["Labels"]["com.docker.compose.container-number"]))


def clone(template_id: str, name: str, number: int) -> str:
    """Create replica `number` from an existing one, as compose would."""
    t = docker("GET", f"/containers/{template_id}/json")
    labels = dict(t["Config"]["Labels"])
    labels["com.docker.compose.container-number"] = str(number)
    labels.pop("com.docker.compose.replace", None)
    container = f"{name}-{SERVICE}-{number}"
    config = {
        key: t["Config"].get(key)
        for key in ("Image", "Env", "Cmd", "Entrypoint", "WorkingDir", "User", "ExposedPorts")
    }
    config["Labels"] = labels
    config["HostConfig"] = t["HostConfig"]
    config["NetworkingConfig"] = {
        "EndpointsConfig": {
            net: {"Aliases": [SERVICE, container]} for net in t["NetworkSettings"]["Networks"]
        }
    }
    created = docker("POST", "/containers/create?name=" + container, config)
    docker("POST", f"/containers/{created['Id']}/start")
    return container


def answers(host: str) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:8080/health", timeout=1) as response:
            return response.status == 200
    except OSError:
        return False


def scale(n: int) -> dict:
    name = project()
    rows = replicas(name)
    if not rows:
        raise ValueError(f"no {SERVICE} containers to copy; start the stack with `make up` first")
    running = [c for c in rows if c["State"] == "running"]
    started: list[str] = []
    for c in rows:  # stopped replicas first, then new ones
        if len(running) + len(started) >= n:
            break
        if c["State"] != "running":
            docker("POST", f"/containers/{c['Id']}/start")
            started.append(c["Names"][0].lstrip("/"))
    number = int(rows[-1]["Labels"]["com.docker.compose.container-number"])
    while len(running) + len(started) < n:
        number += 1
        started.append(clone(rows[0]["Id"], name, number))
    for c in reversed(running[n:]):
        docker("POST", f"/containers/{c['Id']}/stop?t=5")
        docker("DELETE", f"/containers/{c['Id']}")
    deadline = time.monotonic() + 60
    while started and time.monotonic() < deadline:
        started = [h for h in started if not answers(h)]
        time.sleep(0.5)
    time.sleep(2)  # nginx re-resolves the replicas every second
    return status()


def status() -> dict:
    rows = replicas(project())
    return {
        "running": sum(c["State"] == "running" for c in rows),
        "containers": len(rows),
        "max": MAX_WORKERS,
    }


class Handler(BaseHTTPRequestHandler):
    def reply(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"status": "ok"})
        if self.path == "/workers":
            return self.reply(200, status())
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/workers":
            return self.reply(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            n = int(body.get("workers", 0))
            if not 1 <= n <= MAX_WORKERS:
                raise ValueError(f"workers must be 1 to {MAX_WORKERS}")
            self.reply(200, scale(n))
        except ValueError as exc:
            self.reply(400, {"error": str(exc)})
        except Exception as exc:
            self.reply(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

    def log_message(self, format, *args):
        print("scaler", format % args, flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
