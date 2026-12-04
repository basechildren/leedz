"""Local Compose sidecars and load/demo utilities integrated into the ``leadpulse`` CLI."""

import hashlib
import json
import os
import secrets
import shutil
import smtplib
import socket
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException

from leadpulse.config import Settings
from leadpulse.gmail import Gmail, read_eml
from leadpulse.loadtest import HEADER, MAX_RUN, plan
from leadpulse.models import TERMINAL


def repo_root() -> Path:
    for base in (Path.cwd(), Path(__file__).resolve().parents[2]):
        if (base / "pyproject.toml").is_file() and (base / "src" / "leadpulse").is_dir():
            return base
    return Path.cwd()


# --- Pub/Sub emulator initialization ----------------------------------------------------------


def init_emulators() -> None:
    """Create Pub/Sub emulator topics and push/dead-letter subscriptions (idempotent)."""
    from google.api_core.exceptions import AlreadyExists
    from google.cloud import pubsub_v1
    from google.protobuf.duration_pb2 import Duration

    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "leadpulse-local")
    tasks_name = os.environ.get("TASK_TOPIC", "leadpulse-tasks")
    gmail_name = os.environ.get("GMAIL_TOPIC", "leadpulse-gmail-events")
    push_endpoint = os.environ.get("PUSH_ENDPOINT", "http://workers:8080/tasks")
    gmail_push = os.environ.get("GMAIL_PUSH_ENDPOINT", "http://api:8080/gmail/push")
    ack_deadline = int(os.environ.get("ACK_DEADLINE_SECONDS", "110"))
    max_delivery = int(os.environ.get("MAX_DELIVERY_ATTEMPTS", "10"))
    min_backoff = int(os.environ.get("MIN_BACKOFF_SECONDS", "10"))
    max_backoff = int(os.environ.get("MAX_BACKOFF_SECONDS", "120"))

    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()
    tasks = publisher.topic_path(project, tasks_name)
    dead = publisher.topic_path(project, "leadpulse-dead")
    gmail = publisher.topic_path(project, gmail_name)
    for topic in (tasks, dead, gmail):
        try:
            publisher.create_topic(name=topic)
            print("created", topic, flush=True)
        except AlreadyExists:
            print("exists", topic, flush=True)

    retry = {
        "minimum_backoff": Duration(seconds=min_backoff),
        "maximum_backoff": Duration(seconds=max_backoff),
    }
    dlq = {"dead_letter_topic": dead, "max_delivery_attempts": max_delivery}
    subscriptions = [
        {
            "name": subscriber.subscription_path(project, "leadpulse-worker"),
            "topic": tasks,
            "ack_deadline_seconds": ack_deadline,
            "push_config": {"push_endpoint": push_endpoint},
            "dead_letter_policy": dlq,
            "retry_policy": retry,
        },
        {
            "name": subscriber.subscription_path(project, "leadpulse-gmail-push"),
            "topic": gmail,
            "ack_deadline_seconds": 60,
            "push_config": {"push_endpoint": gmail_push},
            "dead_letter_policy": dlq,
            "retry_policy": retry,
        },
        {"name": subscriber.subscription_path(project, "leadpulse-inspect"), "topic": dead},
    ]
    for req in subscriptions:
        try:
            subscriber.create_subscription(request=req)
            print("created", req["name"], flush=True)
        except AlreadyExists:
            print("exists", req["name"], flush=True)


# --- Local Cloud Scheduler stand-in -----------------------------------------------------------


def run_scheduler() -> None:
    """Periodically POST /ops/sweep, /ops/gmail-sync, and /ops/gmail-watch."""
    api = os.environ.get("API_URL", "http://api:8080").rstrip("/")
    jobs = {
        "/ops/sweep": float(os.environ.get("SWEEP_SECONDS", "60")),
        "/ops/gmail-sync": float(os.environ.get("GMAIL_SYNC_SECONDS", "300")),
        "/ops/gmail-watch": float(os.environ.get("GMAIL_WATCH_SECONDS", "86400")),
    }
    due = {path: time.monotonic() + 5 for path in jobs}
    with httpx.Client(base_url=api, timeout=60.0) as client:
        while True:
            now = time.monotonic()
            for path, interval in jobs.items():
                if now < due[path]:
                    continue
                due[path] = now + interval
                try:
                    resp = client.post(path)
                    print(path, resp.status_code, resp.text, flush=True)
                except Exception as exc:
                    print(path, "failed", type(exc).__name__, exc, flush=True)
            time.sleep(1)


# --- Local Docker worker scaler sidecar -------------------------------------------------------


def create_scaler_app() -> FastAPI:
    """FastAPI sidecar using httpx Unix-socket transport to scale Compose worker replicas."""
    sock_path = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
    service = os.environ.get("SCALE_SERVICE", "worker")
    max_workers = int(os.environ.get("MAX_WORKERS", "8"))

    def docker_client() -> httpx.Client:
        return httpx.Client(
            transport=httpx.HTTPTransport(uds=sock_path),
            base_url="http://docker",
            timeout=60.0,
        )

    def docker(method: str, path: str, body: dict | None = None, params: dict | None = None) -> Any:
        with docker_client() as client:
            resp = client.request(method, path, json=body, params=params)
        if resp.status_code >= 400 and resp.status_code != 304:
            raise RuntimeError(f"docker {method} {path}: {resp.status_code} {resp.text[:200]}")
        return resp.json() if resp.content else None

    def project() -> str:
        return docker("GET", f"/containers/{socket.gethostname()}/json")["Config"]["Labels"][
            "com.docker.compose.project"
        ]

    def replicas(name: str) -> list[dict]:
        filters = json.dumps(
            {
                "label": [
                    f"com.docker.compose.project={name}",
                    f"com.docker.compose.service={service}",
                    "com.docker.compose.oneoff=False",
                ]
            }
        )
        rows = docker("GET", "/containers/json", params={"all": "1", "filters": filters})
        return sorted(rows, key=lambda c: int(c["Labels"]["com.docker.compose.container-number"]))

    def clone(template_id: str, name: str, number: int) -> str:
        t = docker("GET", f"/containers/{template_id}/json")
        labels = {
            **t["Config"]["Labels"],
            "com.docker.compose.container-number": str(number),
        }
        labels.pop("com.docker.compose.replace", None)
        container = f"{name}-{service}-{number}"
        keys = ("Image", "Env", "Cmd", "Entrypoint", "WorkingDir", "User", "ExposedPorts")
        config = {k: t["Config"].get(k) for k in keys}
        config["Labels"] = labels
        config["HostConfig"] = t["HostConfig"]
        config["NetworkingConfig"] = {
            "EndpointsConfig": {
                net: {"Aliases": [service, container]} for net in t["NetworkSettings"]["Networks"]
            }
        }
        created = docker("POST", "/containers/create", body=config, params={"name": container})
        docker("POST", f"/containers/{created['Id']}/start")
        return container

    def status() -> dict:
        rows = replicas(project())
        return {
            "running": sum(c["State"] == "running" for c in rows),
            "containers": len(rows),
            "max": max_workers,
        }

    scaler_app = FastAPI(title="local-scaler")

    @scaler_app.get("/health")
    def health():
        return {"status": "ok"}

    @scaler_app.get("/workers")
    def get_workers():
        return status()

    @scaler_app.post("/workers")
    def set_workers(body: dict):
        try:
            n = int(body.get("workers", 0))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, f"workers must be 1 to {max_workers}") from exc
        if not 1 <= n <= max_workers:
            raise HTTPException(400, f"workers must be 1 to {max_workers}")
        name = project()
        rows = replicas(name)
        if not rows:
            raise HTTPException(400, f"no {service} containers; start the stack first")
        running = [c for c in rows if c["State"] == "running"]
        started: list[str] = []
        for c in rows:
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
            docker("POST", f"/containers/{c['Id']}/stop", params={"t": "5"})
            docker("DELETE", f"/containers/{c['Id']}")
        deadline = time.monotonic() + 60
        while started and time.monotonic() < deadline:
            remaining = []
            for host in started:
                try:
                    if httpx.get(f"http://{host}:8080/health", timeout=1.0).status_code != 200:
                        remaining.append(host)
                except httpx.HTTPError:
                    remaining.append(host)
            started = remaining
            if started:
                time.sleep(0.5)
        time.sleep(2)
        return status()

    return scaler_app


def run_scaler() -> None:
    import uvicorn

    port = int(os.environ.get("PORT", "8099"))
    uvicorn.run(create_scaler_app(), host="0.0.0.0", port=port)


# --- Demo, Gmail, and Load utilities ----------------------------------------------------------


def demo_personas(base_url: str) -> list[dict]:
    root = repo_root()
    personas_dir = root / "samples" / "personas"
    expected = json.loads((personas_dir / "expected.json").read_text())["personas"]
    base = base_url.rstrip("/")
    ids: dict[str, str] = {}
    results: list[dict] = []
    with httpx.Client(base_url=base, timeout=30.0) as client:
        for item in expected:
            req = read_eml(personas_dir / item["file"], item["property"])
            resp = client.post("/api/inquiries", json=req.model_dump())
            if resp.status_code == 409:
                continue
            resp.raise_for_status()
            ids[item["file"]] = resp.json()["id"]
        for item in expected:
            if item["file"] not in ids:
                continue
            deadline = time.monotonic() + 60
            row = client.get(f"/api/inquiries/{ids[item['file']]}").json()
            while row["state"] not in TERMINAL and time.monotonic() < deadline:
                time.sleep(0.5)
                row = client.get(f"/api/inquiries/{ids[item['file']]}").json()
            res = row["result"] or {"answers": [], "review": []}
            results.append(
                {
                    "persona": item["file"][:-4],
                    "property": item["property"],
                    "answered": len(res["answers"]),
                    "escalated": len(res["review"]),
                    "state": row["state"],
                }
            )
    return results


def drop_gmail_samples() -> list[Path]:
    root = repo_root()
    personas = root / "samples" / "personas"
    mailbox = root / ".leadpulse" / "mailbox"
    stamp = time.strftime("%H%M%S")
    written = []
    for item in json.loads((personas / "expected.json").read_text())["personas"]:
        folder = mailbox / item["property"]
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{stamp}-{item['file']}"
        shutil.copy(personas / item["file"], target)
        written.append(target.relative_to(root))
    return written


def authorize_gmail(client_secret: Path, out_path: Path | None = None) -> Path:
    from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-not-found]

    out = out_path or (repo_root() / ".leadpulse" / "authorized.json")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_secret), ["https://www.googleapis.com/auth/gmail.modify"]
    )
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    if not creds.refresh_token:
        raise RuntimeError("No refresh token returned; remove app access and run again")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(creds.to_json())
    out.chmod(0o600)
    return out


def run_gmail_load(
    count: int = 10,
    prop: str | None = None,
    mode: str = "import",
    credentials: Path | None = None,
    gmail_api: str = "http://127.0.0.1:8090",
    api_url: str = "http://127.0.0.1:8010",
    to_addr: str = "leadpulse.cu@gmail.com",
    wait: float = 120.0,
) -> tuple[str, list[dict]]:
    if not 1 <= count <= MAX_RUN:
        raise ValueError(f"count must be 1 to {MAX_RUN}")
    if mode == "smtp" and count > 20:
        raise ValueError("smtp mode sends real email: at most 20 per run")

    root = repo_root()
    personas_dir = root / "samples" / "personas"
    items = [
        p
        for p in json.loads((personas_dir / "expected.json").read_text())["personas"]
        if prop in (None, p["property"])
    ]
    if not items:
        raise ValueError(f"no persona emails for property {prop}")

    run_id = uuid.uuid4().hex[:8]
    sent: list[tuple[int, str, str, float]] = []

    def build_msg(item: dict, n: int):
        msg = BytesParser(policy=policy.default).parsebytes(
            (personas_dir / item["file"]).read_bytes()
        )
        subject = msg["Subject"] or ""
        for hdr in ("Subject", "Message-ID", "To", HEADER):
            del msg[hdr]
        msg["Subject"] = f"[run {run_id} #{n}] {subject}"
        msg["Message-ID"] = f"<{run_id}-{n}-{uuid.uuid4().hex[:8]}@load.example.test>"
        msg["To"] = to_addr
        msg[HEADER] = run_id
        return msg

    if mode == "import":
        cfg = Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            gmail_credentials_file=str(credentials) if credentials else "",
            gmail_api_base="" if credentials else gmail_api,
        )
        gmail = Gmail(cfg)
        labels: dict[str, str] = {}
        for n in range(count):
            item = items[n % len(items)]
            p = item["property"]
            label = labels.get(p) or labels.setdefault(p, gmail.label_id(p))
            msg_id = gmail.import_raw(build_msg(item, n).as_bytes(), label)
            sent.append((n, msg_id, p, time.time()))
    else:
        host, user, password = (os.environ[k] for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=30) as server:
            server.starttls()
            server.login(user, password)
            for n in range(count):
                item = items[n % len(items)]
                msg = build_msg(item, n)
                del msg["From"]
                msg["From"] = user
                msg["Reply-To"] = item["reply_to"]
                server.send_message(msg)
                sent.append((n, "", item["property"], time.time()))
                time.sleep(2)

    headers = {}
    if not api_url.startswith(("http://127.0.0.1", "http://localhost")):
        tok = subprocess.run(
            ["gcloud", "auth", "print-identity-token"], capture_output=True, text=True
        ).stdout.strip()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"

    picked: dict[int, dict] = {}
    deadline = time.monotonic() + wait
    with httpx.Client(base_url=api_url.rstrip("/"), headers=headers, timeout=20.0) as client:
        while len(picked) < len(sent) and time.monotonic() < deadline:
            if mode == "smtp":
                resp = client.get(f"/api/load/{run_id}")
                if resp.status_code == 200 and resp.json().get("accepted", 0) >= len(sent):
                    break
            else:
                for n, message_id, _, _ in sent:
                    if n not in picked:
                        key = hashlib.sha256(f"gmail:{message_id}".encode()).hexdigest()[:32]
                        resp = client.get(f"/api/inquiries/{key}")
                        if resp.status_code == 200:
                            picked[n] = resp.json()
            time.sleep(1)

    rows = []
    for n, message_id, p, at in sent:
        row = picked.get(n)
        intake = (row or {}).get("intake") or {}
        rows.append(
            {
                "n": n,
                "gmail_id": message_id,
                "property": p,
                "delay": f"{intake['noticed'] - at:.1f} s" if intake.get("noticed") else "-",
                "via": intake.get("via", "-"),
                "state": row["state"] if row else "not yet",
            }
        )
    return run_id, rows


def run_load_batch(
    api_url: str = "http://127.0.0.1:8010",
    size: int = 200,
    workers: int | None = None,
    group: str | None = None,
    label: str = "",
    setup: dict | None = None,
    identity_token: bool = False,
    timeout: float = 600.0,
) -> dict:
    headers = {"Content-Type": "application/json"}
    if identity_token:
        token = subprocess.run(
            ["gcloud", "auth", "print-identity-token"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        headers["Authorization"] = f"Bearer {token}"

    run_id = secrets.token_hex(4)
    info: dict = {"size": size, "source": "api", "label": label, "setup": setup or {}}
    if workers:
        info["workers"] = workers
    if group:
        info["group"] = group

    with httpx.Client(base_url=api_url.rstrip("/"), headers=headers, timeout=60.0) as client:
        client.post(f"/api/load/{run_id}", json=info).raise_for_status()

        def send(item: tuple[int, tuple[str, str]]) -> None:
            n, (prop, question) = item
            body = {
                "property_id": prop,
                "message": question,
                "reply_to": f"load-{run_id}-{n}@example.test",
                "load_run": run_id,
            }
            client.post(
                "/api/inquiries",
                json=body,
                headers={"Idempotency-Key": f"load-{run_id}-{n}"},
            ).raise_for_status()

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(send, enumerate(plan(size))))

        deadline = time.monotonic() + timeout
        metrics = {}
        while True:
            metrics = client.get(f"/api/load/{run_id}").json()
            if metrics["completed"] >= size or time.monotonic() > deadline:
                break
            time.sleep(1)

    stages = {s["name"]: s for s in metrics["stages"] if s.get("n")}
    e2e = metrics["e2e_ms"] or {}
    if metrics["completed"] < size:
        raise RuntimeError(f"run {run_id}: only {metrics['completed']}/{size} finished in time")
    return {
        "run": run_id,
        "workers": workers,
        "completed": metrics["completed"],
        "failed": metrics["failed"],
        "throughput_per_s": metrics["throughput_per_s"],
        "p50": e2e.get("p50"),
        "p95": e2e.get("p95"),
        "p99": e2e.get("p99"),
        "queue_p50": stages.get("queue", {}).get("p50"),
        "queue_p95": stages.get("queue", {}).get("p95"),
    }


def run_worker_sweep(
    local: bool = False,
    size: int = 200,
    counts: list[int] | None = None,
    project: str = "leadpulse-cu",
    region: str = "us-central1",
) -> tuple[str, list[dict]]:
    """Run tagged load runs across 1, 2, 4, 8 workers (local Compose or Cloud Run) and restore."""
    root = repo_root()
    counts = counts or [1, 2, 4, 8]
    group = f"sw{int(time.time())}"
    rows: list[dict] = []

    if local:
        ps = subprocess.run(
            ["docker", "compose", "ps", "-q", "worker"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        original = max(1, len([line for line in ps.stdout.splitlines() if line.strip()]))
        try:
            for n in counts:
                subprocess.run(
                    ["docker", "compose", "up", "-d", "--no-recreate", "--scale", f"worker={n}"],
                    cwd=root,
                    check=True,
                    capture_output=True,
                )
                time.sleep(3)
                setup = {"platform": "docker compose", "worker_containers": n}
                rows.append(run_load_batch(size=size, workers=n, group=group, setup=setup))
        finally:
            subprocess.run(
                ["docker", "compose", "up", "-d", "--no-recreate", "--scale", f"worker={original}"],
                cwd=root,
                capture_output=True,
            )
        return group, rows

    def gc(*args: str) -> str:
        res = subprocess.run(
            ["gcloud", "--project", project, "--quiet", *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    worker_json = gc(
        "run", "services", "describe", "leadpulse-worker", "--region", region, "--format=json"
    )
    worker = json.loads(worker_json)
    api_url = gc(
        "run",
        "services",
        "describe",
        "leadpulse-api",
        "--region",
        region,
        "--format=value(status.url)",
    ).strip()
    scaling_mode = (
        worker.get("metadata", {}).get("annotations", {}).get("run.googleapis.com/scalingMode")
    )
    if scaling_mode == "manual":
        raise RuntimeError(
            "leadpulse-worker uses manual scaling; switch back with: "
            f"gcloud run services update leadpulse-worker --region {region} --scaling=auto"
        )
    ann = worker.get("spec", {}).get("template", {}).get("metadata", {}).get("annotations", {})
    orig_min = ann.get("autoscaling.knative.dev/minScale") or "0"
    orig_max = ann.get("autoscaling.knative.dev/maxScale") or "default"
    tmpl_spec = worker.get("spec", {}).get("template", {}).get("spec", {})
    conc = int(tmpl_spec.get("containerConcurrency") or 80)
    try:
        for n in counts:
            gc(
                "run",
                "services",
                "update",
                "leadpulse-worker",
                "--region",
                region,
                f"--min-instances={n}",
                f"--max-instances={n}",
            )
            time.sleep(20)
            setup = {
                "platform": "cloud run",
                "min_instances": n,
                "max_instances": n,
                "concurrency": conc,
            }
            rows.append(
                run_load_batch(
                    api_url=api_url,
                    size=size,
                    workers=n,
                    group=group,
                    setup=setup,
                    identity_token=True,
                )
            )
    finally:
        gc(
            "run",
            "services",
            "update",
            "leadpulse-worker",
            "--region",
            region,
            f"--min-instances={orig_min}",
            f"--max-instances={orig_max}",
        )
    return group, rows
