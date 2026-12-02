"""Twilio webhooks and the local phone simulator, served only by the voice role."""

import hmac
import secrets
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from leadpulse import live, voice
from leadpulse.answering import analyze
from leadpulse.config import Settings
from leadpulse.models import PROPERTIES, Inquiry
from leadpulse.workflow import Workflow


def register_voice_routes(app: FastAPI, cfg: Settings, svc: Callable[[], Workflow]) -> None:
    xml = "application/xml"

    async def twilio(request: Request) -> dict[str, str]:
        params = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
        path = request.url.path + ("?" + request.url.query if request.url.query else "")
        if not voice.verify(cfg, path, params, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403, "Invalid Twilio signature")
        return params

    def calling(key: str):
        row = svc().store.get(key)
        return row if row and row.get("call") and row.get("result") else None

    def pick_up(key: str) -> voice.Script:
        row = calling(key)
        if row is None:
            return voice.unknown_call()

        def picked_up(old):
            return {**old, "call": {**old["call"], "answered": True}} if old else None

        svc().store.mutate(key, picked_up)
        return voice.answer_call(row)

    def hear(key: str, speech: str) -> voice.Script:
        row = calling(key)
        if row is None:
            return voice.unknown_call()
        speech = speech.strip()
        if voice.is_done(speech):
            return voice.turn_response(None, 0)
        asked = Inquiry(
            property_id=row["input"]["property_id"], source_id="call:" + key, message=speech
        )
        analysis = analyze(asked, cfg, svc().book)

        def heard(old):
            return {**old, "call": voice.record_turn(old["call"], speech, analysis)}

        updated = svc().store.mutate(key, heard) or row
        return voice.turn_response(analysis, len(updated["call"]["turns"]))

    @app.post("/voice/answer")
    async def answer(request: Request, id: str):
        await twilio(request)
        if cfg.voice_engine == "live":
            if calling(id) is None:
                return Response(voice.twiml(cfg, id, voice.unknown_call()), media_type=xml)
            token = secrets.token_urlsafe(24)

            def issue(old):
                return {**old, "call": {**old["call"], "stream_token": token}} if old else None

            svc().store.mutate(id, issue)
            return Response(voice.stream_twiml(cfg, id, token), media_type=xml)
        return Response(voice.twiml(cfg, id, pick_up(id)), media_type=xml)

    @app.websocket("/voice/stream")
    async def twilio_stream(ws: WebSocket):
        # Only the TwiML from a signed /voice/answer knows this call's one-time token.
        await ws.accept()
        started = await live.twilio_start(ws)
        if started is None:
            return await ws.close()
        sid, params = started
        key = str(params.get("id", ""))
        row = calling(key)
        expected = (row or {}).get("call", {}).get("stream_token", "")
        if not expected or not hmac.compare_digest(expected, str(params.get("token", ""))):
            return await ws.close(code=1008)

        def spent(old):
            if not old:
                return None
            call = {k: v for k, v in old["call"].items() if k != "stream_token"}
            return {**old, "call": call}

        svc().store.mutate(key, spent)
        await live.Call(cfg, svc(), key, live.TwilioTransport(ws, sid)).run()

    @app.post("/voice/turn")
    async def turn(request: Request, id: str):
        params = await twilio(request)
        script = hear(id, params.get("SpeechResult", ""))
        return Response(voice.twiml(cfg, id, script), media_type=xml)

    @app.post("/voice/status", status_code=204)
    async def status(request: Request, id: str):
        params = await twilio(request)
        state = params.get("CallStatus", "")
        if state in voice.FINAL_STATUSES:
            svc().call_ended(id, state, params.get("CallDuration", ""))
        return Response(status_code=204)

    if cfg.voice_mode == "simulated":

        @app.get("/sim/calls")
        def ringing():
            return [
                {
                    "id": r["id"],
                    "phone": r["call"].get("phone"),
                    "property": PROPERTIES[r["input"]["property_id"]],
                    "message": r["input"]["message"],
                    "status": r["call"]["status"],
                    "answered": bool(r["call"].get("answered")),
                    "started": r["call"].get("started"),
                    "engine": cfg.voice_engine,
                }
                for r in svc().store.recent(100)
                if r["state"] == "CALLING" and r.get("call")
            ]

        @app.websocket("/sim/stream/{key}")
        async def sim_stream(ws: WebSocket, key: str):
            await ws.accept()
            if calling(key) is None:
                return await ws.close(code=1008)
            await live.Call(cfg, svc(), key, live.BrowserTransport(ws)).run()

        @app.post("/sim/calls/{key}/answer")
        def sim_answer(key: str):
            return pick_up(key).json()

        @app.post("/sim/calls/{key}/turn")
        def sim_turn(key: str, body: dict):
            return hear(key, str(body.get("speech", ""))).json()

        @app.post("/sim/calls/{key}/end")
        def sim_end(key: str, body: dict):
            state = str(body.get("status", "completed"))
            if state not in voice.FINAL_STATUSES:
                raise HTTPException(422, "Unknown call status")
            row = svc().call_ended(key, state)
            if row is None:
                raise HTTPException(404, "Call not found")
            return {"state": row["state"], "call": row["call"]["status"]}

        app.mount(
            "/",
            StaticFiles(directory=Path(__file__).parent / "phone", html=True),
            name="phone",
        )
