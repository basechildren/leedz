"""Talk to an agent: Gemini Live WebSocket session orchestration and audio loop."""

import array
import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

from leadpulse import profiles, voice_agent
from leadpulse.answering import RENT_EXCEPTION, THREAT, rule_kind
from leadpulse.config import Settings
from leadpulse.parsing import question_key, sentences

log = logging.getLogger("uvicorn.error")
IN_RATE = 16000
OUT_RATE = 24000
GOODBYE_GRACE = 2.5  # seconds of audio allowed to finish playing after end_call
# Batch parallel function calls arriving together so the model speaks one combined reply.
TOOL_BATCH_SECONDS = 0.3
WRAP_UP_LEAD = 60  # seconds before the cap when the agent is told to wrap up
QUIET_SECONDS = 6.0

WRAP_UP = (
    "(System note, not from the caller: about one minute is left on this call. Finish your"
    " current answer, start no new topics, tell the caller anything still open goes to the"
    " manager, ask whether they want the email recap (set_follow_up), say goodbye, then call"
    " end_call. Record or flag nothing because of this note.)"
)
QUIET = (
    "(System note, not from the caller: the caller has been quiet for a few seconds after your"
    " answer. Briefly ask one forward-moving question—such as whether they have another question,"
    " want to check tour times, or are ready to wrap up. Do not repeat your last answer.)"
)
QUIET_TOOLS = {"record_details"}
PLACEHOLDER_TIME = re.compile(
    r"^(?:the )?(?:caller'?s? |prospect'?s? )?(?:preferred|desired|chosen|selected|any)?\s*"
    r"(?:day|date|time|slot|window)(?:\s*(?:and|or|/)\s*(?:day|date|time|slot|window))?$"
    r"|^(?:tbd|to be (?:determined|decided|confirmed)|not (?:yet )?(?:specified|known|given)|"
    r"unknown|none|n/a)$",
    re.I,
)
SILENT_SAVE = (
    "Saved quietly. Do not mention it and do not repeat or rephrase what you already said;"
    " if you had finished your answer, say nothing more and wait for the caller."
)


class Transport(Protocol):
    async def receive(self) -> bytes | None: ...  # 16 kHz PCM16; None when caller hangs up
    async def play(self, pcm: bytes) -> None: ...  # 24 kHz PCM16
    async def interrupt(self) -> None: ...  # caller barged in: drop queued audio
    async def event(self, data: dict) -> None: ...  # transcript and tool activity for console
    async def close(self) -> None: ...


class Call:
    """One live voice conversation bridged to Gemini Live."""

    def __init__(self, cfg: Settings, workflow, key: str, transport: Transport):
        self.cfg = cfg
        self.workflow = workflow
        self.key = key
        self.transport = transport
        self.transcript: list[dict] = []
        self.ending = False
        self.hung_up = False
        self.spoke_after_end = False
        self.answered: dict[str, dict] = {}
        self.flagged: set[str] = set()
        self.session = None
        self.wrap_up_sent = False
        self.wrap_up_due = 0.0
        self.new_line = False
        self.pending_calls: list = []
        self.batches: set[asyncio.Task] = set()
        self.activity: str | None = None
        self.details = None
        self.audio_in = 0
        self.agent_until = 0.0
        self.caller_at = 0.0
        self.agent_done = False
        self.quiet_sent = True
        self.spoke_since_tool = False
        self.spoke_since_caller = False
        self._persist_queue: asyncio.Queue[Callable[[], Any] | None] | None = None
        self._persist_task: asyncio.Task | None = None

    def _enqueue_write(self, fn: Callable[[], Any]) -> None:
        if self._persist_queue is not None:
            self._persist_queue.put_nowait(fn)
        else:
            fn()

    async def _persist_loop(self) -> None:
        assert self._persist_queue is not None
        while True:
            fn = await self._persist_queue.get()
            try:
                if fn is None:
                    return
                await asyncio.to_thread(fn)
            except Exception:
                log.exception("live call persistence failed inquiry=%s", self.key)
            finally:
                self._persist_queue.task_done()

    async def _drain_writes(self) -> None:
        if self._persist_queue is None or self._persist_task is None:
            return
        self._persist_queue.put_nowait(None)
        await self._persist_task
        self._persist_queue = None
        self._persist_task = None

    def facts(self, record: dict) -> str:
        """The property's current details, for the instructions (empty if they cannot load)."""
        try:
            prop = record["input"]["property_id"]
            profile = self.workflow.profiles.get(prop)
            if not profile.revision:
                profile = profiles.seed(self.workflow.book, prop)
            self.details = profile
            return profiles.facts_text(profile)
        except Exception:
            log.exception("live facts failed inquiry=%s", self.key)
            return ""

    # --- persistence ----------------------------------------------------------------------

    def update_call(self, change):
        def write():
            def apply(old):
                if not old or not old.get("call"):
                    return None
                return {**old, "call": change(old["call"])}

            return self.workflow.store.mutate(self.key, apply)

        self._enqueue_write(write)

    def set_activity(self, activity: str | None):
        if activity == self.activity:
            return
        self.activity = activity
        self.update_call(lambda call: {**call, "activity": activity})

    def add_turn(self, turn: dict):
        self.update_call(lambda call: {**call, "turns": [*call.get("turns", []), turn]})

    def heard(self, who: str, text: str):
        """Accumulate streamed transcription, one entry per speaker turn."""
        if not text:
            return
        if self.transcript and self.transcript[-1]["who"] == who and not self.new_line:
            self.transcript[-1]["text"] += text
        else:
            self.transcript.append({"who": who, "text": text, "at": time.time()})
            self.new_line = False

    def save_transcript(self):
        lines = [{**t, "text": " ".join(t["text"].split())} for t in self.transcript]
        self.update_call(lambda call: {**call, "transcript": lines})

    def settle_talk_request(self):
        """Clear 'talk only' open items and callback placeholders once the prospect spoke."""
        if not any(t["who"] == "caller" for t in self.transcript):
            return

        def apply(old):
            if not old or not old.get("result"):
                return None
            result = old["result"]
            review = [q for q in result.get("review", []) if not voice_agent.talk_only(q)]
            for done in ("Callback requested.", "No supported policy question identified."):
                if done in review:
                    review.remove(done)
            opened = [
                o
                for o in result.get("open", [])
                if not voice_agent.talk_only(o.get("question", ""))
            ]
            changed = {**result, "review": review, "open": opened}
            changed.pop("callback", None)
            return {**old, "result": changed}

        self.workflow.store.mutate(self.key, apply)

    def flag_missed_requests(self):
        """Safety net: flag spoken rent/fee exceptions and threats if the model missed the tool."""
        reviewed = " ".join(
            q.lower()
            for turn in (self.workflow.store.get(self.key) or {}).get("call", {}).get("turns", [])
            for q in turn["review"]
        )
        for line in self.transcript:
            if line["who"] != "caller":
                continue
            for sentence in sentences(" ".join(line["text"].split())):
                if (
                    RENT_EXCEPTION.search(sentence) or THREAT.search(sentence)
                ) and sentence.lower() not in reviewed:
                    self.flag(sentence, "asked on the call")

    def waiting_for_answer(self) -> bool:
        """True when the agent's latest turn asks a question and the caller has not replied yet."""
        return bool(
            self.transcript
            and self.transcript[-1]["who"] == "agent"
            and "?" in self.transcript[-1]["text"]
        )

    # --- tools ------------------------------------------------------------------------------

    async def tool(self, record: dict, name: str, args: dict) -> dict:
        """Run one tool call; failures become fallback replies rather than dropping the call."""
        try:
            return await self.run_tool(record, name, args)
        except Exception as exc:
            log.exception("tool %s failed inquiry=%s", name, self.key)
            return {
                "error": type(exc).__name__,
                "say": "Tell the caller you will have the manager follow up on that.",
            }

    def flag(self, question: str, reason: str = ""):
        self.add_turn(
            {
                "at": time.time(),
                "question": question,
                "answers": [],
                "review": [question],
                "reason": reason,
            }
        )

    async def run_tool(self, record: dict, name: str, args: dict) -> dict:
        if name == "search_handbook":
            question = str(args.get("question", "")).strip()
            if not question:
                return {"error": "question is required"}
            key = question_key(question)
            cached = self.answered.get(key)
            if cached is not None:
                return cached
            response, turn = await asyncio.to_thread(
                voice_agent.handbook_answer,
                self.cfg,
                self.workflow,
                record,
                question,
                self.details,
            )
            self.answered[key] = response
            self.add_turn(turn)
            await self.transport.event({"type": "tool", "name": name, "args": args, **response})
            return response
        if name == "flag_for_manager":
            question = str(args.get("question", "")).strip() or "Caller request"
            if rule_kind(question) == "tenant_privacy":
                return await self.run_tool(record, "search_handbook", {"question": question})
            reason = str(args.get("reason", "")).strip()
            key = question_key(question)
            if key in self.flagged:
                return {"flagged": True}
            self.flagged.add(key)
            self.flag(question, reason)
            await self.transport.event({"type": "tool", "name": name, "args": args})
            return {"flagged": True}
        if name == "record_details":
            learned = {
                k: " ".join(str(args[k]).split()) for k in voice_agent.DETAILS if args.get(k)
            }
            if not learned:
                return {"error": "pass at least one field"}
            self.update_call(
                lambda call: {**call, "details": {**call.get("details", {}), **learned}}
            )
            await self.transport.event({"type": "tool", "name": name, "args": learned})
            return {"saved": sorted(learned), "note": SILENT_SAVE}
        if name == "request_tour":
            when = " ".join(str(args.get("proposed_time", "")).split())
            if not when or PLACEHOLDER_TIME.match(when):
                return {"error": "ask the caller which specific day and time works for them"}
            notes = " ".join(str(args.get("notes", "")).split())
            tour = {"proposed_time": when, "notes": notes, "at": time.time()}
            tour_turn = {
                "at": tour["at"],
                "question": f"Tour request for {when} (to confirm)",
                "answers": [],
                "review": [f"Tour request for {when} (to confirm)"],
                "reason": notes,
            }

            def save_tour(call):
                turns = [
                    t
                    for t in call.get("turns", [])
                    if not (t.get("review") and t["review"][0].startswith("Tour request for "))
                ]
                return {**call, "tour": tour, "turns": [*turns, tour_turn]}

            self.update_call(save_tour)
            await self.transport.event({"type": "tool", "name": name, "args": tour})
            return {"recorded": True, "say": "The manager will confirm the tour time."}
        if name == "set_follow_up":
            if self.waiting_for_answer():
                return {
                    "error": "You just asked the caller a question and they have not answered yet."
                    " Stop speaking and wait for their reply before calling set_follow_up."
                }
            email = bool(args.get("send_email"))
            documents = email and bool(args.get("send_documents"))
            self.update_call(lambda call: {**call, "email": email, "documents": documents})
            await self.transport.event(
                {"type": "tool", "name": name, "args": {"email": email, "documents": documents}}
            )
            return {"saved": True, "email": email, "documents": documents}
        if name == "end_call":
            if self.waiting_for_answer():
                return {
                    "error": "You just asked the caller a question and they have not answered yet."
                    " Stop speaking and wait for their reply before calling end_call."
                }
            self.ending = True
            self.spoke_after_end = False
            await self.transport.event({"type": "tool", "name": name, "args": {}})
            return {
                "ok": True,
                "next": "If you have not said goodbye yet, say one short goodbye sentence now;"
                " if you already did, say nothing. The line then closes.",
            }
        return {"error": "unknown tool"}

    # --- session loop -----------------------------------------------------------------------

    async def run(self):
        from google import genai
        from google.genai import types

        record = await asyncio.to_thread(self.workflow.store.get, self.key)
        if not record or not record.get("call") or not record.get("result"):
            await self.transport.event({"type": "error", "message": "Call not found"})
            await self.transport.close()
            return
        self._persist_queue = asyncio.Queue()
        self._persist_task = asyncio.create_task(self._persist_loop())
        self.update_call(lambda call: {**call, "answered": True, "engine": "gemini-live"})

        lang = self.cfg.voice_language.strip()
        langs = [lang] if lang else None
        prop = voice_agent.PROPERTIES.get(record["input"]["property_id"], "")
        vocab = [prop] if prop else None
        voice_cfg = (
            types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg.voice_name)
            )
            if self.cfg.voice_name
            else None
        )
        speech = (
            types.SpeechConfig(voice_config=voice_cfg, language_code=lang or None)
            if voice_cfg or lang
            else None
        )
        facts = await asyncio.to_thread(self.facts, record)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=voice_agent.instructions(record, facts, language=lang or "en-US"),
            tools=[types.Tool(function_declarations=voice_agent.TOOLS)],  # pyright: ignore[reportArgumentType]
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=langs,
                custom_vocabulary=vocab,
            ),
            output_audio_transcription=types.AudioTranscriptionConfig(language_codes=langs),
            speech_config=speech,
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    silence_duration_ms=900,
                )
            ),
            context_window_compression=types.ContextWindowCompressionConfig(
                trigger_tokens=25600,
                sliding_window=types.SlidingWindow(target_tokens=12800),
            ),
        )
        client = genai.Client(
            vertexai=True,
            project=self.cfg.voice_project or self.cfg.google_cloud_project,
            location=self.cfg.voice_location,
        )
        started = time.time()
        try:
            async with client.aio.live.connect(
                model=self.cfg.voice_model, config=config
            ) as session:
                self.session = session
                await self.transport.event({"type": "connected", "model": self.cfg.voice_model})
                await session.send_client_content(
                    turns=types.Content(
                        role="user",
                        parts=[types.Part(text="(The prospect has joined the voice chat.)")],
                    ),
                    turn_complete=True,
                )
                upstream = asyncio.create_task(self.pump_caller(session, types))
                model = asyncio.create_task(self.pump_model(session, record, types))
                watchdog = asyncio.create_task(self.watch(model, types))
                try:
                    with contextlib.suppress(asyncio.CancelledError):
                        await model
                finally:
                    watchdog.cancel()
                    upstream.cancel()
                    for batch in list(self.batches):
                        batch.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await upstream
        except Exception as exc:
            if self.hung_up:
                log.info("live call closed after hang-up inquiry=%s (%s)", self.key, exc)
            else:
                log.exception("live call failed inquiry=%s", self.key)
                await self.transport.event({"type": "error", "message": type(exc).__name__})
        finally:
            heard = sum(1 for t in self.transcript if t["who"] == "caller")
            log.info(
                "live call ended inquiry=%s seconds=%d audio_chunks=%d caller_lines=%d",
                self.key,
                time.time() - started,
                self.audio_in,
                heard,
            )
            self.set_activity(None)
            self.save_transcript()
            await self._drain_writes()
            await asyncio.to_thread(self.settle_talk_request)
            await asyncio.to_thread(self.flag_missed_requests)
            duration = str(int(time.time() - started))
            await asyncio.to_thread(self.workflow.call_ended, self.key, "completed", duration)
            await self.transport.event({"type": "ended"})
            await self.transport.close()

    async def wrap_up(self, types, now: bool = False):
        if self.wrap_up_sent or self.ending or self.session is None:
            return
        self.wrap_up_sent = True
        await self.transport.event({"type": "wrap_up"})
        with contextlib.suppress(Exception):
            await self.session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=WRAP_UP)]),
                turn_complete=now,
            )

    async def watch(self, model: asyncio.Task, types):
        started = time.time()
        limit = self.cfg.voice_max_call_seconds
        ending_since = None
        while not model.done():
            await asyncio.sleep(0.5)
            elapsed = time.time() - started
            if elapsed > limit - WRAP_UP_LEAD and not self.wrap_up_due:
                self.wrap_up_due = time.time()
            if self.wrap_up_due and time.time() - self.wrap_up_due > 15:
                await self.wrap_up(types, now=True)
            if self.ending and ending_since is None:
                ending_since = time.time()
            await self.nudge_if_quiet(types)
            late = ending_since is not None and time.time() - ending_since > 10
            if late or self.hung_up or elapsed > limit:
                model.cancel()
                return

    async def nudge_if_quiet(self, types):
        now = time.time()
        if (
            not self.agent_done
            or self.quiet_sent
            or self.ending
            or self.pending_calls
            or self.session is None
            or now - max(self.agent_until, self.caller_at) < QUIET_SECONDS
        ):
            return
        self.quiet_sent = True
        last = self.transcript[-1] if self.transcript else None
        if last and last["who"] == "agent" and last["text"].rstrip().endswith("?"):
            return
        with contextlib.suppress(Exception):
            await self.session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=QUIET)]),
                turn_complete=True,
            )

    async def pump_caller(self, session, types):
        while True:
            chunk = await self.transport.receive()
            if chunk is None:
                self.ending = self.hung_up = True
                return
            self.audio_in += 1
            if loud(chunk):
                self.caller_at = time.time()
                self.agent_done = False
            await session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={IN_RATE}")
            )

    async def answer_tools(self, session, record, types):
        await asyncio.sleep(TOOL_BATCH_SECONDS)
        calls, self.pending_calls = self.pending_calls, []
        results = [
            (call, await self.tool(record, call.name or "", dict(call.args or {})))
            for call in calls
        ]
        # Check speech flags after awaiting tools so audio that started mid-lookup counts.
        spoke_tool = self.spoke_since_tool
        spoke_caller = self.spoke_since_caller
        replies = []
        for call, result in results:
            reply = types.FunctionResponse(id=call.id, name=call.name, response=result)
            has_error = isinstance(result, dict) and "error" in result
            blocked_wait = call.name in {"set_follow_up", "end_call"} and has_error and spoke_caller
            non_blocking_reply = call.name in {
                "search_handbook",
                "flag_for_manager",
                "request_tour",
            }
            already_spoke = (
                spoke_tool
                if call.name == "search_handbook"
                or (call.name == "flag_for_manager" and "answers" in (result or {}))
                else spoke_caller
            )
            if (
                call.name in QUIET_TOOLS
                or blocked_wait
                or (non_blocking_reply and not has_error and already_spoke)
            ):
                reply.scheduling = types.FunctionResponseScheduling.SILENT
            elif non_blocking_reply:
                reply.scheduling = types.FunctionResponseScheduling.WHEN_IDLE
            replies.append(reply)
        await session.send_tool_response(function_responses=replies)
        if replies and all(
            r.scheduling == types.FunctionResponseScheduling.SILENT for r in replies
        ):
            self.set_activity(None)
            await self.transport.event({"type": "activity", "activity": None})

    async def pump_model(self, session, record, types):
        while True:
            async for message in session.receive():
                if getattr(message, "go_away", None):
                    log.warning("live go_away inquiry=%s", self.key)
                    await self.wrap_up(types, now=True)
                if message.tool_call and message.tool_call.function_calls:
                    if not self.pending_calls:
                        self.spoke_since_tool = False
                    self.new_line = True
                    await self.transport.event({"type": "turn"})
                    if any(c.name != "end_call" for c in message.tool_call.function_calls):
                        self.set_activity("processing")
                        await self.transport.event({"type": "activity", "activity": "processing"})
                    if not self.pending_calls:
                        batch = asyncio.create_task(self.answer_tools(session, record, types))
                        self.batches.add(batch)
                        batch.add_done_callback(self.batches.discard)
                    self.pending_calls += message.tool_call.function_calls
                content = message.server_content
                if content is None:
                    continue
                if content.interrupted:
                    self.spoke_since_caller = False
                    self.set_activity("caller")
                    await self.transport.event({"type": "activity", "activity": "caller"})
                    await self.transport.interrupt()
                if content.input_transcription and content.input_transcription.text:
                    self.caller_at = time.time()
                    self.agent_done = False
                    self.quiet_sent = False
                    self.spoke_since_caller = False
                    self.set_activity("caller")
                    self.heard("caller", content.input_transcription.text)
                    await self.transport.event(
                        {"type": "caller", "text": content.input_transcription.text}
                    )
                if content.output_transcription and content.output_transcription.text:
                    self.set_activity("agent")
                    await self.transport.event({"type": "activity", "activity": "agent"})
                    self.heard("agent", content.output_transcription.text)
                    await self.transport.event(
                        {"type": "agent", "text": content.output_transcription.text}
                    )
                if content.model_turn:
                    for part in content.model_turn.parts or []:
                        if part.inline_data and part.inline_data.data:
                            seconds = len(part.inline_data.data) / (OUT_RATE * 2)
                            self.agent_until = max(self.agent_until, time.time()) + seconds
                            self.agent_done = False
                            self.spoke_since_tool = True
                            self.spoke_since_caller = True
                            self.set_activity("agent")
                            self.spoke_after_end = self.ending
                            await self.transport.play(part.inline_data.data)
                if content.turn_complete or content.interrupted:
                    await self.transport.event({"type": "turn"})
                if content.turn_complete:
                    self.agent_done = True
                    self.new_line = True
                    self.save_transcript()
                    await self.transport.event({"type": "activity", "activity": None})
                    if self.wrap_up_due:
                        await self.wrap_up(types)
                    if self.ending and (self.spoke_after_end or self.hung_up):
                        break
            if self.hung_up:
                return
            if self.ending:
                await asyncio.sleep(GOODBYE_GRACE)
                return


def loud(chunk: bytes, threshold: int = 1500) -> bool:
    """True when a 16-bit PCM chunk has speech-level sound (peak above about -27 dBFS)."""
    samples = array.array("h")
    samples.frombytes(chunk[: len(chunk) - len(chunk) % 2])
    return bool(samples) and max(map(abs, samples)) > threshold


class BrowserTransport:
    """The console's Talk to an agent WebSocket: binary frames are PCM16 audio, text is JSON."""

    def __init__(self, ws):
        self.ws = ws

    async def receive(self) -> bytes | None:
        while True:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                return None
            if message.get("bytes"):
                return message["bytes"]
            if message.get("text") and '"hangup"' in message["text"]:
                return None

    async def send(self, **kwargs):
        with contextlib.suppress(Exception):
            if "data" in kwargs:
                await self.ws.send_bytes(kwargs["data"])
            else:
                await self.ws.send_json(kwargs["json"])

    async def play(self, pcm: bytes) -> None:
        await self.send(data=pcm)

    async def interrupt(self) -> None:
        await self.send(json={"type": "interrupt"})

    async def event(self, data: dict) -> None:
        await self.send(json=data)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close()
