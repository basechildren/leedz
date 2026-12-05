"""Unit tests for the unified CLI, onboarding helpers, and FastAPI scaler sidecar."""

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leadpulse import ops_cloud, ops_local
from leadpulse.cli import app


def test_cli_help_lists_core_and_lifecycle_commands():
    runner = CliRunner()
    root_res = runner.invoke(app, ["--help"])
    assert root_res.exit_code == 0
    for cmd in ("setup", "up", "down", "cloud", "submit", "list", "demo"):
        assert cmd in root_res.output

    cloud_res = runner.invoke(app, ["cloud", "--help"])
    assert cloud_res.exit_code == 0
    for cmd in ("up", "down", "stop", "start", "proxy", "verify", "sweep"):
        assert cmd in cloud_res.output


def test_tfvars_round_trip(tmp_path):
    path = tmp_path / "terraform.tfvars"
    ops_cloud._write_tfvars(
        path,
        {
            "project_id": "my-proj",
            "expected_project_number": "123456",
            "worker_limit": 4,
            "talk_to_agent": True,
            "gemini_model": "",
        },
    )
    parsed = ops_cloud._parse_tfvars(path)
    assert parsed["project_id"] == "my-proj"
    assert parsed["expected_project_number"] == "123456"
    assert parsed["worker_limit"] == "4"
    assert parsed["talk_to_agent"] == "true"
    assert parsed["gemini_model"] == ""


def test_setup_non_interactive_copies_env_example(tmp_path, monkeypatch):
    (tmp_path / ".env.example").write_text("PROFILE=local\nLLM_BACKEND=fake\n")
    monkeypatch.setattr(ops_cloud, "repo_root", lambda: tmp_path)
    ops_cloud.setup_wizard(scope="local", non_interactive=True)
    assert (tmp_path / ".env").read_text() == "PROFILE=local\nLLM_BACKEND=fake\n"


def test_cli_up_defaults_to_non_interactive(monkeypatch):
    calls: list[tuple[bool, bool]] = []
    monkeypatch.setattr(
        ops_cloud,
        "local_up",
        lambda non_interactive=True, build=True: calls.append((non_interactive, build)),
    )
    runner = CliRunner()
    assert runner.invoke(app, ["up"]).exit_code == 0
    assert runner.invoke(app, ["up", "--interactive", "--no-build"]).exit_code == 0
    assert calls == [(True, True), (False, False)]


def test_scaler_app_validates_bounds(monkeypatch):
    client = TestClient(ops_local.create_scaler_app())
    assert client.get("/health").json() == {"status": "ok"}
    assert client.post("/workers", json={"workers": 0}).status_code == 400
    assert client.post("/workers", json={"workers": 99}).status_code == 400
    assert client.post("/workers", json={"workers": "bad"}).status_code == 400
