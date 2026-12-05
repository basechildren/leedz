"""Unified LeadPulse CLI (API client, local/cloud lifecycle, onboarding, and compose helpers)."""

import json
import os
import time
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
from rich.console import Console
from rich.table import Table

from leadpulse import ops_cloud, ops_local
from leadpulse.gmail import read_eml
from leadpulse.models import EXAMPLE, PROPERTIES, TERMINAL, Property

app = typer.Typer(
    name="leadpulse", help="LeadPulse CLI and lifecycle manager", no_args_is_help=True
)
cloud_app = typer.Typer(help="Google Cloud deployment, proxy, verify, and teardown")
gmail_app = typer.Typer(help="Fake and real Gmail inbox helpers")
load_app = typer.Typer(help="Load test and worker sweep helpers")
local_app = typer.Typer(help="Internal Compose container entrypoints", hidden=True)

app.add_typer(cloud_app, name="cloud")
app.add_typer(gmail_app, name="gmail")
app.add_typer(load_app, name="load")
app.add_typer(local_app, name="local")

console = Console()


def _base_url(url: str | None) -> str:
    return (url or os.environ.get("LEADPULSE_URL", "http://127.0.0.1:8010")).rstrip("/")


def _call(url: str | None, path: str, method: str = "GET", payload: dict | None = None) -> object:
    try:
        resp = httpx.request(method, _base_url(url) + path, json=payload, timeout=60.0)
        resp.raise_for_status()
        return resp.json() if resp.content else {}
    except httpx.HTTPError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


# --- Onboarding & lifecycle -------------------------------------------------------------------


@app.command()
def setup(
    scope: Annotated[
        Literal["all", "local", "cloud"], typer.Option(help="Configure local, cloud, or both")
    ] = "all",
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Use default .env values")
    ] = False,
) -> None:
    """Interactive first-clone configuration wizard for local and Google Cloud."""
    ops_cloud.setup_wizard(scope=scope, non_interactive=non_interactive)


@app.command()
def up(
    interactive: Annotated[
        bool, typer.Option("--interactive", help="Run setup wizard before starting")
    ] = False,
    non_interactive: Annotated[bool, typer.Option("--non-interactive", hidden=True)] = False,
    no_build: Annotated[
        bool, typer.Option("--no-build", help="Start without rebuilding images")
    ] = False,
) -> None:
    """Start the local Docker Compose stack (auto-configures offline defaults on first run)."""
    ops_cloud.local_up(non_interactive=non_interactive or not interactive, build=not no_build)


@app.command()
def down(
    volumes: Annotated[
        bool, typer.Option("--volumes", "-v", help="Also remove named volumes")
    ] = False,
) -> None:
    """Stop the local Docker Compose stack cleanly."""
    ops_cloud.local_down(volumes=volumes)


# --- Cloud commands ---------------------------------------------------------------------------


@cloud_app.command("up")
def cloud_up(
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Fail instead of prompting")
    ] = False,
    skip_build: Annotated[
        bool, typer.Option("--skip-build", help="Reuse last pushed image digest")
    ] = False,
    proxy: Annotated[
        bool, typer.Option("--proxy", help="Open local Cloud Run proxy when ready")
    ] = False,
) -> None:
    """Bootstrap GCP, build/push image, and deploy LeadPulse via Terraform."""
    ops_cloud.cloud_up(non_interactive=non_interactive, skip_build=skip_build, proxy=proxy)


@cloud_app.command("down")
def cloud_down(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip destroy confirmation")] = False,
) -> None:
    """Destroy the cloud application stack cleanly (Firestore and tfstate stay intact)."""
    ops_cloud.cloud_down(yes=yes)


@cloud_app.command("stop")
def cloud_stop() -> None:
    """Pause Cloud Scheduler jobs so an idle cloud deployment incurs minimal cost."""
    ops_cloud.cloud_pause(pause=True)


@cloud_app.command("start")
def cloud_start() -> None:
    """Resume Cloud Scheduler jobs after `leadpulse cloud stop`."""
    ops_cloud.cloud_pause(pause=False)


@cloud_app.command("proxy")
def cloud_proxy(
    port: Annotated[int, typer.Option(help="Local port for Cloud Run proxy")] = 8011,
) -> None:
    """Open the private Cloud Run console locally via gcloud run services proxy."""
    ops_cloud.cloud_proxy(port=port)


@cloud_app.command("verify")
def cloud_verify(
    with_gemini: Annotated[bool, typer.Option("--with-gemini")] = False,
    with_gmail: Annotated[bool, typer.Option("--with-gmail")] = False,
    with_voice: Annotated[bool, typer.Option("--with-voice")] = False,
    with_email: Annotated[bool, typer.Option("--with-email")] = False,
    no_smoke: Annotated[bool, typer.Option("--no-smoke")] = False,
) -> None:
    """Verify Cloud Run, IAM, Storage packets, Firestore, Pub/Sub, Scheduler, and smoke flow."""
    code = ops_cloud.cloud_verify(
        with_gemini=with_gemini,
        with_gmail=with_gmail,
        with_voice=with_voice,
        with_email=with_email,
        smoke=not no_smoke,
    )
    if code:
        raise typer.Exit(code)


@cloud_app.command("sweep")
def cloud_sweep(
    size: Annotated[int, typer.Option(help="Inquiries per worker tier")] = 200,
    workers: Annotated[str, typer.Option(help="Space-separated worker counts")] = "1 2 4 8",
    project: Annotated[str, typer.Option(help="GCP project ID")] = "leadpulse-cu",
    region: Annotated[str, typer.Option(help="GCP region")] = "us-central1",
) -> None:
    """Run a tagged load comparison across Cloud Run worker counts and restore settings."""
    counts = [int(w) for w in workers.split()]
    group, rows = ops_local.run_worker_sweep(
        local=False, size=size, counts=counts, project=project, region=region
    )
    _print_sweep(group, rows)


# --- Inquiry API client commands --------------------------------------------------------------


@app.command()
def submit(
    key: Annotated[str, typer.Option("--key", help="Stable idempotency / source ID")],
    prop: Annotated[str, typer.Option("--property", help="Property slug")] = "aspen-court",
    message: Annotated[str, typer.Option("--message", help="Inquiry text")] = EXAMPLE,
    reply_to: Annotated[str, typer.Option("--reply-to")] = "prospect@example.test",
    wait: Annotated[bool, typer.Option("--wait", help="Poll until terminal state")] = False,
    url: Annotated[str | None, typer.Option("--url", help="API base URL")] = None,
) -> None:
    """Submit an inquiry to the running API."""
    if prop not in PROPERTIES:
        console.print(f"[red]Unknown property {prop}[/red] ({', '.join(PROPERTIES)})")
        raise typer.Exit(2)
    result = _call(
        url,
        "/api/inquiries",
        "POST",
        {"property_id": prop, "source_id": key, "message": message, "reply_to": reply_to},
    )
    assert isinstance(result, dict)
    if wait:
        deadline = time.monotonic() + 120
        while result.get("state") not in TERMINAL:
            if time.monotonic() >= deadline:
                console.print(f"[red]Timed out waiting for {result['id']}[/red]")
                raise typer.Exit(1)
            time.sleep(0.25)
            fetched = _call(url, f"/api/inquiries/{result['id']}")
            assert isinstance(fetched, dict)
            result = fetched
    print(json.dumps(result, indent=2))
    if result.get("state") == "FAILED":
        raise typer.Exit(1)


@app.command("list")
def list_inquiries(url: Annotated[str | None, typer.Option("--url")] = None) -> None:
    """List recent inquiries from the API."""
    print(json.dumps(_call(url, "/api/inquiries"), indent=2))


@app.command()
def show(inquiry_id: str, url: Annotated[str | None, typer.Option("--url")] = None) -> None:
    """Show one inquiry JSON record."""
    print(json.dumps(_call(url, f"/api/inquiries/{inquiry_id}"), indent=2))


@app.command("import-eml")
def import_eml(
    path: Path,
    prop: Annotated[str, typer.Option("--property", help="Property slug")],
    url: Annotated[str | None, typer.Option("--url")] = None,
) -> None:
    """Import a .eml file as an inquiry."""
    if prop not in PROPERTIES:
        console.print(f"[red]Unknown property {prop}[/red]")
        raise typer.Exit(2)
    typed_prop: Property = prop  # type: ignore[assignment]
    req = read_eml(path, typed_prop)
    print(json.dumps(_call(url, "/api/inquiries", "POST", req.model_dump()), indent=2))


@app.command()
def sweep(url: Annotated[str | None, typer.Option("--url")] = None) -> None:
    """Trigger POST /ops/sweep."""
    print(json.dumps(_call(url, "/ops/sweep", "POST"), indent=2))


@app.command("gmail-sync")
def gmail_sync(url: Annotated[str | None, typer.Option("--url")] = None) -> None:
    """Trigger POST /ops/gmail-sync."""
    print(json.dumps(_call(url, "/ops/gmail-sync", "POST"), indent=2))


@app.command()
def demo(url: Annotated[str, typer.Option("--url")] = "http://127.0.0.1:8010") -> None:
    """Submit the persona sample emails to the running API and show outcomes."""
    rows = ops_local.demo_personas(url)
    table = Table(title="Persona Demo Results")
    for col in ("Persona", "Property", "Answered", "Escalated", "State"):
        table.add_column(col)
    for r in rows:
        table.add_row(
            r["persona"],
            r["property"],
            str(r["answered"]),
            str(r["escalated"]),
            r["state"],
        )
    console.print(table)


# --- Gmail helpers ----------------------------------------------------------------------------


@gmail_app.command("drop")
def gmail_drop() -> None:
    """Drop persona .eml files into the local fake Gmail mailbox."""
    for rel in ops_local.drop_gmail_samples():
        console.print(f"dropped {rel}")


@gmail_app.command("auth")
def gmail_auth(
    client_secret: Path,
    out: Annotated[Path | None, typer.Option("--out", help="Output authorized.json path")] = None,
) -> None:
    """Run one-time OAuth consent flow for Gmail access."""
    dest = ops_local.authorize_gmail(client_secret, out)
    console.print(f"[green]Wrote[/green] {dest}")


@gmail_app.command("load")
def gmail_load(
    count: Annotated[int, typer.Option("--count")] = 10,
    prop: Annotated[str | None, typer.Option("--property")] = None,
    mode: Annotated[Literal["import", "smtp"], typer.Option("--mode")] = "import",
    credentials: Annotated[Path | None, typer.Option("--credentials")] = None,
    gmail_api: Annotated[str, typer.Option("--gmail-api")] = "http://127.0.0.1:8090",
    api_url: Annotated[str, typer.Option("--api-url")] = "http://127.0.0.1:8010",
    to_addr: Annotated[str, typer.Option("--to")] = "leadpulse.cu@gmail.com",
    wait: Annotated[float, typer.Option("--wait")] = 120.0,
) -> None:
    """Import persona emails into Gmail / fake-gmail and time ingestion."""
    run_id, rows = ops_local.run_gmail_load(
        count=count,
        prop=prop,
        mode=mode,
        credentials=credentials,
        gmail_api=gmail_api,
        api_url=api_url,
        to_addr=to_addr,
        wait=wait,
    )
    table = Table(title=f"Gmail Load Run {run_id}")
    for col in ("#", "Gmail ID", "Property", "Pickup", "Via", "State"):
        table.add_column(col)
    for r in rows:
        table.add_row(str(r["n"]), r["gmail_id"], r["property"], r["delay"], r["via"], r["state"])
    console.print(table)


# --- Load helpers -----------------------------------------------------------------------------


def _print_sweep(group: str, rows: list[dict]) -> None:
    table = Table(title=f"Worker Sweep {group}")
    for col in ("Workers", "Throughput/s", "p50 ms", "p95 ms", "p99 ms", "Queue p50"):
        table.add_column(col)
    for r in rows:
        table.add_row(
            str(r["workers"]),
            str(r["throughput_per_s"]),
            str(r["p50"]),
            str(r["p95"]),
            str(r["p99"]),
            str(r["queue_p50"]),
        )
    console.print(table)


@load_app.command("run")
def load_run(
    api: Annotated[str, typer.Option("--api")] = "http://127.0.0.1:8010",
    size: Annotated[int, typer.Option("--size")] = 200,
    workers: Annotated[int | None, typer.Option("--workers")] = None,
    group: Annotated[str | None, typer.Option("--group")] = None,
    label: Annotated[str, typer.Option("--label")] = "",
    identity_token: Annotated[bool, typer.Option("--identity-token")] = False,
) -> None:
    """Run one tagged load test through the HTTP API."""
    res = ops_local.run_load_batch(
        api_url=api,
        size=size,
        workers=workers,
        group=group,
        label=label,
        identity_token=identity_token,
    )
    print(json.dumps(res))


@load_app.command("sweep")
def load_sweep(
    local: Annotated[bool, typer.Option("--local/--cloud")] = True,
    size: Annotated[int, typer.Option("--size")] = 200,
    workers: Annotated[str, typer.Option("--workers")] = "1 2 4 8",
    project: Annotated[str, typer.Option("--project")] = "leadpulse-cu",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
) -> None:
    """Compare throughput across worker counts (local Compose or Cloud Run)."""
    counts = [int(w) for w in workers.split()]
    group, rows = ops_local.run_worker_sweep(
        local=local, size=size, counts=counts, project=project, region=region
    )
    _print_sweep(group, rows)


# --- Internal Compose container entrypoints ---------------------------------------------------


@local_app.command("init")
def local_init() -> None:
    ops_local.init_emulators()


@local_app.command("scheduler")
def local_scheduler() -> None:
    ops_local.run_scheduler()


@local_app.command("scaler")
def local_scaler() -> None:
    ops_local.run_scaler()


def main(argv: list[str] | None = None) -> int:
    app(args=argv)
    return 0


if __name__ == "__main__":
    main()
