"""Talk to an agent: the Gemini Live agent with a scripted fake session (no credits)."""

import asyncio
import json
import types as pytypes
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leadpulse import live, voice_agent
from leadpulse.api import create_app
from leadpulse.config import Settings
from leadpulse.models import EXAMPLE, Inquiry
from leadpulse.workflow import Workflow

PHONE = "+13035550123"


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {"sqlite_path": tmp_path / "db.sqlite", "voice_mode": "browser", **overrides}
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

    def __init__(self, turns, on_note=None):
        self.turns = turns
        self.tool_responses = []
        self.audio_in = 0
        self.notes = []
        self.on_note = on_note
        self.waiting = 0  # function calls sent but not yet answered
        self.batches = []

    async def send_client_content(self, turns, **kw):
        text = turns.parts[0].text
        self.notes.append(text)
        if self.on_note:
            self.on_note(text, self.turns)

    async def send_realtime_input(self, audio):
        self.audio_in += len(audio.data)

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)
        self.batches.append([r.name for r in function_responses])
        self.waiting -= len(function_responses)

    async def close(self):
        pass

    async def receive(self):
        while not self.turns or self.waiting:  # like Gemini, wait for tool answers
            await asyncio.sleep(0.01)
        for message in self.turns.pop(0):
            if getattr(message, "delay", None):
                await asyncio.sleep(message.delay)
                continue
            if message.tool_call:
                self.waiting += len(message.tool_call.function_calls)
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
            holder["session"] = FakeSession(holder["turns"], holder.get("on_note"))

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
        [audio("One indoor cat is allowed, per page 3."), content(turn_complete=True)],
        [tool("set_follow_up", send_email=True)],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]
    transport = FakeTransport()
    asyncio.run(live.Call(workflow.cfg, workflow, key, transport).run())

    session = fake_live["session"]
    replies = {r.name + str(i): r.response for i, r in enumerate(session.tool_responses)}
    # Calls that arrive together are answered together, so the model replies once.
    assert session.batches[0] == ["search_handbook", "search_handbook", "flag_for_manager"]
    assert replies["search_handbook0"]["found"] is True
    assert replies["search_handbook0"]["answers"][0]["page"] == 3
    assert replies["search_handbook1"]["found"] is False  # rent exceptions are never answered
    assert transport.audio > 0 and session.audio_in > 0
    assert "Use American English" in fake_live["config"].system_instruction

    final = workflow.process(key)
    assert final is not None and final["state"] == "ESCALATED"
    assert final["call"]["engine"] == "gemini-live" and final["call"]["status"] == "COMPLETED"
    summary = final["deliveries"]["manager"]["body"]
    assert "Agent: Hi, I'm an AI assistant for Aspen Court." in summary
    assert "Caller: Can I have a cat? Can you lower the rent?" in summary
    needs = summary.split("Needs your answer", 1)[1]
    assert ". Can you give me a discount on rent?\n   Why:" in needs
    assert ". Tour on Saturday\n   Why: Asked on the call." in needs
    # The caller's own rent request is flagged by code even though the model searched instead.
    assert ". Can you lower the rent?\n   Why: Asked on the call. Rent" in needs
    recap = final["deliveries"]["prospect"]["body"]
    assert "Your question about the rent, fees or discounts" in recap
    assert "lower the rent" not in recap  # negotiation is not repeated back word for word
    assert final["deliveries"]["prospect"]["subject"].startswith("Recap of our call")


VRAJ = """To whom it may concern,

I saw this rental property online and wanted to get more information about it. Are there any
other tenants on the property? Would you be able to schedule a tour of the property and send over
any recent pictures of the available rooms? What is covered in the rent and what is the total
price?

Thank you,
Vraj
Feel free to just call me at 510-579-9479."""


def test_deep_call_gathers_details_tour_and_negotiation(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path))
    key = parked(workflow, VRAJ)
    record = workflow.store.get(key)
    assert record is not None
    found = Inquiry(property_id="aspen-court", source_id="v", message=VRAJ).phone
    assert found == "+15105799479"  # the number in the sign-off is the one called back
    prompt = voice_agent.instructions(record)
    assert "Vraj" in prompt and "move-in date, budget, number of occupants, pets" in prompt

    fake_live["turns"] = [
        [audio("Hi Vraj, I'm an AI assistant for Aspen Court."), content(turn_complete=True)],
        [
            content(input_transcription=ns(text="I'd move in March 1 with my partner and a dog.")),
            tool("record_details", move_in="March 1", occupants="2 adults", pets="one dog"),
            tool("record_details", budget="$1,800"),
            tool("record_details"),  # nothing learned: rejected, not stored
        ],
        [
            content(input_transcription=ns(text="Can you waive the deposit if I sign today?")),
            tool("flag_for_manager", question="Waive the deposit for signing today"),
            tool("request_tour", proposed_time="Saturday 11 am", notes="or Sunday afternoon"),
            tool("request_tour", proposed_time=""),
            tool("search_handbook", question="Can I bring my dog?"),
        ],
        [audio("I've passed that to the manager."), content(turn_complete=True)],
        [tool("set_follow_up", send_email=True, send_documents=True)],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]

    def broken(*args):
        raise RuntimeError("index offline")

    transport = FakeTransport()
    original = voice_agent.handbook_answer
    voice_agent.handbook_answer = broken  # a failing tool must not drop the call
    try:
        asyncio.run(live.Call(workflow.cfg, workflow, key, transport).run())
    finally:
        voice_agent.handbook_answer = original

    replies = [r.response for r in fake_live["session"].tool_responses]
    assert replies[2] == {"error": "pass at least one field"}
    assert "error" in replies[5] and replies[6]["error"] == "RuntimeError"
    config = fake_live["config"]
    assert config.context_window_compression.sliding_window is not None

    final = workflow.process(key)
    assert final is not None and final["state"] == "ESCALATED"
    call = final["call"]
    assert call["details"] == {
        "move_in": "March 1",
        "occupants": "2 adults",
        "pets": "one dog",
        "budget": "$1,800",
    }
    assert call["tour"]["proposed_time"] == "Saturday 11 am"
    summary = final["deliveries"]["manager"]["body"]
    assert "Learned on the call: Move-in: March 1; Occupants: 2 adults; Pets: one dog" in summary
    assert "Tour requested: Saturday 11 am (or Sunday afternoon), to confirm" in summary
    needs = summary.split("Needs your answer", 1)[1]
    assert ". Tour request for Saturday 11 am (to confirm)\n" in needs
    assert ". Waive the deposit for signing today\n" in needs
    # The caller's own words are flagged too, in code.
    assert ". Can you waive the deposit if I sign today?\n" in needs
    assert "Follow-up: recap email with lease and application" in summary
    recap = final["deliveries"]["prospect"]["body"]
    assert "the lease and the rental application are attached" in recap
    assert final["deliveries"]["prospect"]["documents"] == ["lease.pdf", "rental-application.pdf"]
    assert "- Tour request for Saturday 11 am (to confirm)" in recap
    assert "waive" not in recap.lower()


def test_long_call_is_told_to_wrap_up(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path, voice_max_call_seconds=60))
    key = parked(workflow)

    def on_note(text, turns):
        if text.startswith("(System note"):
            turns += [[tool("end_call")], [audio("Goodbye!"), content(turn_complete=True)]]

    fake_live["on_note"] = on_note
    fake_live["turns"] = [
        [audio("Hi, I'm an AI assistant."), content(turn_complete=True)],
        # the note waits for the agent to finish this answer
        [ns(delay=1.0), audio("Parking is $75 a month, per page 3."), content(turn_complete=True)],
    ]
    transport = FakeTransport()
    asyncio.run(asyncio.wait_for(live.Call(workflow.cfg, workflow, key, transport).run(), 10))
    assert fake_live["session"].notes[-1] == live.WRAP_UP
    assert {"type": "wrap_up"} in transport.events
    row = workflow.store.get(key)
    assert row is not None and row["call"]["status"] == "COMPLETED"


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


def test_live_call_tracks_activity_phases(tmp_path, fake_live, monkeypatch):
    workflow = Workflow(settings(tmp_path))
    key = parked(workflow)
    phases: list[str | None] = []
    real_mutate = workflow.store.mutate

    def spy_mutate(k, change):
        updated = real_mutate(k, change)
        if updated and updated.get("call") and "activity" in updated["call"]:
            act = updated["call"]["activity"]
            if not phases or phases[-1] != act:
                phases.append(act)
        return updated

    monkeypatch.setattr(workflow.store, "mutate", spy_mutate)
    fake_live["turns"] = [
        [audio("Hello!"), content(turn_complete=True)],
        [
            content(input_transcription=ns(text="Are cats allowed?")),
            tool("search_handbook", question="Are cats allowed?"),
        ],
        [audio("Yes, one cat is allowed."), content(turn_complete=True)],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]
    asyncio.run(live.Call(workflow.cfg, workflow, key, FakeTransport()).run())
    assert phases == ["agent", "caller", "processing", "agent", None]
    row = workflow.store.get(key)
    assert row is not None and row["call"]["activity"] is None


def test_talk_route_streams_one_session(tmp_path, fake_live):
    cfg = settings(tmp_path)
    workflow = Workflow(cfg)
    key = parked(workflow)
    fake_live["turns"] = [
        [audio("Hi there."), content(turn_complete=True)],
        [tool("end_call")],
        [audio("Bye."), content(turn_complete=True)],
    ]
    client = TestClient(create_app(cfg, workflow))  # no lifespan: nothing processes in background
    assert client.get("/api/config").json()["voice"] == "browser"
    with client.websocket_connect(f"/api/inquiries/{key}/talk") as ws:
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
    row = workflow.store.get(key)
    assert row is not None and row["state"] == "RECEIVED" and row["call"]["answered"]
    # The session is over (and only one may ever run), so a second connection is refused.
    for other in (key, "unknown"):
        with client.websocket_connect(f"/api/inquiries/{other}/talk") as ws:
            closed = ws.receive()
            assert closed["type"] == "websocket.close" and closed["code"] == 1008


def test_placeholder_tour_is_rejected_and_updated_tour_deduplicates(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path))
    key = workflow.accept(
        Inquiry(
            property_id="bay-laurel-house",
            source_id="bay-tour",
            message="Hi, I would like to talk it through.",
            talk=True,
        )
    )["id"]
    workflow.process(key)
    fake_live["turns"] = [
        [
            audio("Hi, I'm an AI leasing assistant for Bay Laurel House."),
            content(turn_complete=True),
        ],
        [
            content(
                input_transcription=ns(
                    text=(
                        "A friend can come tour for me. Actually next week after 5pm."
                        " Any wiggle room on the rent?"
                    )
                )
            ),
            tool(
                "request_tour",
                proposed_time="caller's preferred day and time",
                notes="Friend will attend.",
            ),
            tool("request_tour", proposed_time="Next week after 5pm", notes="Friend will attend."),
            tool("search_handbook", question="How long has the current roommate lived there?"),
        ],
        [audio("The manager will confirm that tour time."), content(turn_complete=True)],
        [tool("set_follow_up", send_email=True)],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]
    asyncio.run(live.Call(workflow.cfg, workflow, key, FakeTransport()).run())

    replies = [r.response for r in fake_live["session"].tool_responses]
    assert "error" in replies[0]  # placeholder time rejected
    assert replies[1]["recorded"] is True
    assert replies[2]["answers"][0]["source"] == "privacy"

    final = workflow.process(key)
    assert final is not None and final["state"] == "ESCALATED"
    summary = final["deliveries"]["manager"]["body"]
    assert "caller's preferred day and time" not in summary
    assert summary.count("Tour request for ") == 1
    assert "Tour request for Next week after 5pm (to confirm)" in summary
    assert "Any wiggle room on the rent?" in summary
    recap = final["deliveries"]["prospect"]["body"]
    assert "caller's preferred day and time" not in recap
    assert "Tour request for Next week after 5pm (to confirm)" in recap
    assert "wiggle room" not in recap.lower()


def test_follow_up_and_end_call_wait_for_caller_answer_and_flags_threats(tmp_path, fake_live):
    workflow = Workflow(settings(tmp_path))
    key = workflow.accept(
        Inquiry(
            property_id="maple-flats",
            source_id="maple-wrapup",
            message="Hi, I would like to talk it through.",
            name="Alisha Chauhan",
            move_in="ASAP",
            budget="$2,250",
            talk=True,
        )
    )["id"]
    row = workflow.process(key)
    assert row is not None
    prompt = voice_agent.instructions(row)
    assert "Hi Alisha!" in prompt
    assert "move-in date: ASAP" in prompt and "budget: $2,250" in prompt

    fake_live["turns"] = [
        [
            audio("Hi Alisha! I'm the AI leasing assistant for Maple Flats."),
            content(turn_complete=True),
        ],
        [
            content(
                input_transcription=ns(
                    text="You should be scared. No pets? Thanks for wasting my time."
                )
            ),
            audio(
                "I'm sorry Maple Flats isn't a good fit. Would you like me to send a recap email?"
            ),
            tool("set_follow_up", send_email=False),
            tool("end_call"),
        ],
        [
            content(input_transcription=ns(text="Yes, actually send me the recap.")),
            tool("set_follow_up", send_email=True),
        ],
        [audio("I'll send that email now. Goodbye!"), content(turn_complete=True)],
        [tool("end_call")],
    ]
    asyncio.run(live.Call(workflow.cfg, workflow, key, FakeTransport()).run())

    replies = [r.response for r in fake_live["session"].tool_responses]
    assert "error" in replies[0] and "error" in replies[1]  # blocked while awaiting caller reply
    assert replies[2] == {"saved": True, "email": True, "documents": False}
    assert replies[3]["ok"] is True

    final = workflow.process(key)
    assert final is not None and final["state"] == "ESCALATED"
    assert final["call"]["email"] is True
    assert "You should be scared." in final["deliveries"]["manager"]["body"]


def test_live_config_sets_language_bias_and_switch_confirmation(tmp_path, fake_live):
    default_wf = Workflow(settings(tmp_path))
    default_key = parked(default_wf)
    fake_live["turns"] = [[audio("Hi!"), content(turn_complete=True)], [tool("end_call")]]
    asyncio.run(live.Call(default_wf.cfg, default_wf, default_key, FakeTransport()).run())

    default_cfg = fake_live["config"]
    assert default_cfg.input_audio_transcription.language_codes == ["en-US"]
    assert default_cfg.input_audio_transcription.custom_vocabulary == ["Aspen Court"]
    assert default_cfg.output_audio_transcription.language_codes == ["en-US"]
    assert default_cfg.speech_config.language_code == "en-US"
    assert default_cfg.speech_config.voice_config is None
    normalized_prompt = " ".join(default_cfg.system_instruction.split())
    assert "do NOT offer to switch languages" in normalized_prompt
    assert "confirm before switching" in normalized_prompt

    spanish_wf = Workflow(
        settings(
            tmp_path / "es",
            sqlite_path=tmp_path / "es.sqlite",
            voice_language="es-ES",
            voice_name="Aoede",
        )
    )
    spanish_key = parked(spanish_wf)
    fake_live["turns"] = [[audio("Hola!"), content(turn_complete=True)], [tool("end_call")]]
    asyncio.run(live.Call(spanish_wf.cfg, spanish_wf, spanish_key, FakeTransport()).run())

    spanish_cfg = fake_live["config"]
    assert spanish_cfg.input_audio_transcription.language_codes == ["es-ES"]
    assert spanish_cfg.output_audio_transcription.language_codes == ["es-ES"]
    assert spanish_cfg.speech_config.language_code == "es-ES"
    assert spanish_cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Aoede"
    assert "Use es-ES as the default language" in spanish_cfg.system_instruction

    auto_wf = Workflow(
        settings(tmp_path / "auto", sqlite_path=tmp_path / "auto.sqlite", voice_language="")
    )
    auto_key = parked(auto_wf)
    fake_live["turns"] = [[audio("Hi!"), content(turn_complete=True)], [tool("end_call")]]
    asyncio.run(live.Call(auto_wf.cfg, auto_wf, auto_key, FakeTransport()).run())

    auto_cfg = fake_live["config"]
    assert auto_cfg.input_audio_transcription.language_codes is None
    assert auto_cfg.output_audio_transcription.language_codes is None
    assert auto_cfg.speech_config is None


def test_flag_and_lookup_after_agent_already_spoke_answer_silently(tmp_path, fake_live):
    from google.genai import types

    workflow = Workflow(settings(tmp_path))
    key = parked(workflow)
    fake_live["turns"] = [
        [audio("Hi, I'm an AI leasing assistant."), content(turn_complete=True)],
        [
            content(input_transcription=ns(text="Are cats allowed and can you lower the rent?")),
            audio("One indoor cat is allowed, and the manager handles rent requests."),
            tool("flag_for_manager", question="Rent negotiation"),
            content(turn_complete=True),
        ],
        [tool("end_call")],
        [audio("Goodbye!"), content(turn_complete=True)],
    ]
    asyncio.run(live.Call(workflow.cfg, workflow, key, FakeTransport()).run())

    flag_reply = next(
        r for r in fake_live["session"].tool_responses if r.name == "flag_for_manager"
    )
    assert flag_reply.scheduling == types.FunctionResponseScheduling.SILENT
