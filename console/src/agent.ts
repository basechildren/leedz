// Talk to an agent: streams the microphone to the API's Gemini Live session and plays its voice.
// Gemini Live takes 16 kHz 16-bit mono PCM and returns 24 kHz. One session at a time, kept outside
// React so minimizing the call view does not hang up.

export type TalkState = "idle" | "connecting" | "live" | "ended";
export type Talk = { id: string; state: TalkState; error: string };
type Listener = () => void;

// An AudioWorklet in a 16 kHz context hands Float32 frames to the page.
const CAPTURE = `class Capture extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; }
}
registerProcessor("capture", Capture);`;

type Session = {
  id: string;
  ws: WebSocket;
  out: AudioContext;
  mic?: MediaStream;
  ctx?: AudioContext;
  playAt: number;
  sources: Set<AudioBufferSourceNode>;
};

let session: Session | null = null;
let snapshot: Talk = { id: "", state: "idle", error: "" };
const listeners = new Set<Listener>();

function set(state: TalkState, error = snapshot.error, id = snapshot.id) {
  snapshot = { id, state, error };
  listeners.forEach((l) => l());
}

/** The latest session, for useSyncExternalStore; compare its id with the inquiry shown. */
export const talkSnapshot = (): Talk => snapshot;

export function onTalk(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function play(s: Session, buffer: ArrayBuffer) {
  const pcm = new Int16Array(buffer);
  const samples = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) samples[i] = pcm[i] / 0x8000;
  const audio = s.out.createBuffer(1, samples.length, 24000);
  audio.copyToChannel(samples, 0);
  const src = s.out.createBufferSource();
  src.buffer = audio;
  src.connect(s.out.destination);
  s.playAt = Math.max(s.playAt, s.out.currentTime);
  src.start(s.playAt);
  s.playAt += audio.duration;
  s.sources.add(src);
  src.onended = () => s.sources.delete(src);
}

function finish(s: Session, message = "") {
  if (session !== s) return;
  session = null;
  s.mic?.getTracks().forEach((t) => t.stop());
  void s.ctx?.close();
  void s.out.close();
  set("ended", message);
}

/** Answer: open the session for one inquiry and start the microphone. */
export async function startTalk(id: string): Promise<void> {
  if (session) return;
  // Playback and the socket handlers come first so the agent's opening words are never dropped.
  const out = new AudioContext({ sampleRate: 24000 });
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/inquiries/${encodeURIComponent(id)}/talk`);
  ws.binaryType = "arraybuffer";
  const s: Session = { id, ws, out, playAt: 0, sources: new Set() };
  session = s;
  set("connecting", "", id);
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return play(s, e.data as ArrayBuffer);
    const ev = JSON.parse(e.data) as { type: string; message?: string };
    if (ev.type === "connected") set("live");
    else if (ev.type === "interrupt") {
      s.sources.forEach((src) => src.stop());
      s.playAt = 0;
    } else if (ev.type === "error") set(snapshot.state, ev.message ?? "The agent hit an error.");
  };
  ws.onclose = (e) =>
    finish(s, e.code === 1008 ? "This conversation was already answered or has ended." : snapshot.error);
  try {
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
    });
    const ctx = new AudioContext({ sampleRate: 16000 });
    await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([CAPTURE], { type: "text/javascript" })));
    const node = new AudioWorkletNode(ctx, "capture");
    node.port.onmessage = (e: MessageEvent<Float32Array>) => {
      if (ws.readyState !== WebSocket.OPEN) return;
      const f = e.data;
      const pcm = new Int16Array(f.length);
      for (let i = 0; i < f.length; i++) pcm[i] = Math.max(-1, Math.min(1, f[i])) * 0x7fff;
      ws.send(pcm.buffer);
    };
    ctx.createMediaStreamSource(mic).connect(node);
    if (session === s) Object.assign(s, { mic, ctx });
    else {
      mic.getTracks().forEach((t) => t.stop());
      void ctx.close();
    }
  } catch (e) {
    ws.close();
    finish(s, e instanceof Error ? `Microphone: ${e.message}` : "The microphone is not available.");
  }
}

/** Hang up: the agent ends the session and the recap email follows. */
export function hangUp(): void {
  if (session?.ws.readyState === WebSocket.OPEN) session.ws.send(JSON.stringify({ type: "hangup" }));
  else if (session) finish(session);
}
