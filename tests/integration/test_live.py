"""Gemini Live agent: tools follow the email rules, the call is recorded, codecs round-trip.

The Live session is replaced by a scripted fake so these tests use no credits."""

import asyncio
import json
import types as pytypes
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from leadpulse import live
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import EXAMPLE, Inquiry
from leadpulse.workflow import Workflow

PHONE = "+13035550123"


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {"sqlite_path": tmp_path / "db.sqlite", "voice_mode": "simulated", **overrides}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def parked(workflow: Workflow, message: str = EXAMPLE) -> str:
    key = workflow.accept(
        Inquiry(property_id="aspen-court", source_id="live", message=message, phone=PHONE)
    )["id"]
    row = workflow.process(key)
    assert row is not None and row["state"] == "CALLING"
    return key


def ns(**kw):
    return pytypes.SimpleNamespace(**kw)


def content(**kw):
    base = dict(
        interrupted=False,
        input_transcription=None,
        output_transcription=None,
        model_turn=None,
        turn_complete=False,
    )
    return ns(tool_call=None, server_content=ns(**{**base, **kw}))


def tool(name, **args):
    return ns(
        tool_call=ns(function_calls=[ns(id=name + "-1", name=name, args=args)]),
        server_content=None,
    )


class FakeSession:
    """Plays a fixed script of server messages, one turn per receive() call."""

    def __init__(self, turns):
        self.turns = turns
        self.tool_responses = []
        self.audio_in = 0

    async def send_client_content(self, **kw):
        pass

    async def send_realtime_input(self, audio):
        self.audio_in += len(audio.data)

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)

    async def close(self):
        pass

    async def receive(self):
        if not self.turns:
            await asyncio.sleep(3600)
        for message in self.turns.pop(0):
            yield message


class FakeTransport:
    def __init__(self):
        self.events, self.audio = [], 0

    async def receive(self) -> bytes | None:
        await asyncio.sleep(0.01)
        return b"\0\0" * 160

    async def play(self, pcm):
        self.audio += len(pcm)

    async def interrupt(self):
        self.events.append({"type": "interrupt"})

    async def event(self, data):
        self.events.append(data)

    async def close(self):
        pass


@pytest.fixture
def fake_live(monkeypatch):
    """Install a fake ``google.genai`` client whose Live session plays ``holder['turns']``."""
    holder: dict = {}

    class Connect:
        def __init__(self, model, config):
            holder["config"] = config
            holder["session"] = FakeSession(holder["turns"])

        async def __aenter__(self):
            return holder["session"]

        async def __aexit__(self, *exc):
            return False

    class Client:
        def __init__(self, **kw):
            self.aio = ns(live=ns(connect=Connect))

    import google.genai

    monkeypatch.setattr(google.genai, "Client", Client)
    return holder


def audio(text):
    return content(
        output_transcription=ns(text=text),
        model_turn=ns(parts=[ns(inline_data=ns(data=b"\1\0" * 2400))]),
    )


def test_live_call_uses_handbook_and_flags(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path))
    key = parked(workflow)
    fake_live["turns"] = [
        [audio("Hi, I'm an AI assistant for Aspen Court."), content(turn_complete=True)],
        [
            content(input_transcription=ns(text="Can I have a cat? Can you lower the rent?")),
            tool("search_handbook", question="Can I bring my indoor cat?"),
            tool("search_handbook", question="Can you give me a discount on rent?"),
            tool("flag_for_manager", question="Tour on Saturday", reason="scheduling"),
        ],
        [audio("One indoor cat is permitted, per page 2."), content(turn_complete=True)],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]
    transport = FakeTransport()
    asyncio.run(live.Call(workflow.cfg, workflow, key, transport).run())

    session = fake_live["session"]
    replies = {r.name + str(i): r.response for i, r in enumerate(session.tool_responses)}
    assert replies["search_handbook0"]["found"] is True
    assert replies["search_handbook0"]["answers"][0]["page"] == 2
    assert replies["search_handbook1"]["found"] is False  # rent exceptions are never answered
    assert transport.audio > 0 and session.audio_in > 0
    assert "Use American English" in fake_live["config"].system_instruction

    final = workflow.process(key)
    assert final is not None and final["state"] == "ESCALATED"
    assert final["call"]["engine"] == "gemini-live" and final["call"]["status"] == "COMPLETED"
    summary = final["deliveries"]["manager"]["body"]
    assert "Agent: Hi, I'm an AI assistant for Aspen Court." in summary
    assert "Caller: Can I have a cat? Can you lower the rent?" in summary
    assert "Review: Can you give me a discount on rent?" in summary
    assert "Review: Tour on Saturday (scheduling)" in summary
    # The caller's own rent request is flagged by code even though the model searched instead.
    assert "Review: Can you lower the rent? (asked on the call)" in summary
    assert final["deliveries"]["prospect"]["subject"].startswith("Recap of our call")


def test_caller_hangup_ends_call(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path))
    key = parked(workflow)
    fake_live["turns"] = [[audio("Hello?")]]

    class HangsUp(FakeTransport):
        async def receive(self) -> bytes | None:
            await asyncio.sleep(0.05)
            return None

    asyncio.run(asyncio.wait_for(live.Call(workflow.cfg, workflow, key, HangsUp()).run(), 5))
    row = workflow.store.get(key)
    assert row is not None and row["call"]["status"] == "COMPLETED"
    assert row["outbox"] == "pending"  # back in the queue for the recap email


def test_browser_stream_route(tmp_path, fake_live):
    cfg = settings(tmp_path, role="voice")
    workflow = Workflow(cfg)
    key = parked(workflow)
    fake_live["turns"] = [[audio("Hi there."), content(turn_complete=True)], [tool("end_call")]]
    with TestClient(create_app(cfg, workflow)) as client:
        assert client.get("/sim/calls").json()[0]["engine"] == "live"
        with client.websocket_connect(f"/sim/stream/{key}") as ws:
            ws.send_bytes(b"\0\0" * 160)
            seen = []
            while True:
                message = ws.receive()
                if message.get("text"):
                    event = json.loads(message["text"])
                    seen.append(event["type"])
                    if event["type"] == "ended":
                        break
        assert seen[0] == "connected" and "tool" in seen
        assert client.get("/sim/calls").json() == []  # call left the ringing list
        with client.websocket_connect("/sim/stream/unknown") as ws:
            assert ws.receive()["type"] == "websocket.close"


def test_twilio_stream_requires_token(tmp_path, fake_live):
    cfg = settings(tmp_path, role="voice", voice_mode="twilio", voice_base_url="https://v.test")
    workflow = Workflow(cfg.model_copy(update={"voice_mode": "simulated"}))
    key = parked(workflow)
    with TestClient(create_app(cfg, workflow)) as client:
        with client.websocket_connect("/voice/stream") as ws:
            ws.send_text(
                json.dumps(
                    {
                        "event": "start",
                        "start": {"streamSid": "MZ1", "customParameters": {"id": key}},
                    }
                )
            )
            closed = ws.receive()
            assert closed["type"] == "websocket.close" and closed["code"] == 1008
    assert workflow.store.get(key)["state"] == "CALLING"  # pyright: ignore[reportOptionalSubscript]


def test_ulaw_and_resampling_round_trip():
    t = np.arange(8000) / 8000
    tone = (8000 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    decoded = live.ulaw_decode(live.ulaw_encode(tone))
    assert np.max(np.abs(decoded.astype(int) - tone)) < 300  # mu-law quantization
    up = live.resample(tone, 8000, 16000)
    assert len(up) == 16000
    assert len(live.model_to_phone(np.zeros(2400, np.int16).tobytes())) == 800  # 100 ms
    assert len(live.phone_to_model(bytes([0xFF]) * 160)) == 640  # 20 ms at 16 kHz
