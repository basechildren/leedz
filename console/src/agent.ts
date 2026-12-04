// Talk to an agent: streams the microphone to the API's Gemini Live session and plays its voice.
// Gemini Live takes 16 kHz 16-bit mono PCM and returns 24 kHz. One session at a time, kept outside
// React so minimizing the call view does not hang up.

export type TalkState = "idle" | "connecting" | "live" | "ended";
export type Caption = { who: "agent" | "caller"; text: string };
export type Talk = { id: string; state: TalkState; error: string; captions: Caption[]; hearing: boolean };
type Listener = () => void;

// An AudioWorklet in a 16 kHz context hands Float32 frames (128 samples) to the page.
const CAPTURE = `class Capture extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; }
}
registerProcessor("capture", Capture);`;
const CHUNK = 640; // 40 ms at 16 kHz per WebSocket frame, instead of one frame every 8 ms
const KEEP = 6; // caption lines kept for the view

type Session = {
  id: string;
  ws: WebSocket;
  out: AudioContext;
  ctx: AudioContext;
  mic?: MediaStream;
  playAt: number;
  sources: Set<AudioBufferSourceNode>;
  newLine: boolean;
};

let session: Session | null = null;
let snapshot: Talk = { id: "", state: "idle", error: "", captions: [], hearing: false };
const listeners = new Set<Listener>();

function set(change: Partial<Talk>) {
  snapshot = { ...snapshot, ...change };
  listeners.forEach((l) => l());
}

/** The latest session, for useSyncExternalStore; compare its id with the inquiry shown. */
export const talkSnapshot = (): Talk => snapshot;

export function onTalk(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Streamed transcription arrives in fragments: extend the speaker's line, or start a new one. */
function caption(s: Session, who: Caption["who"], text: string) {
  const lines = [...snapshot.captions];
  const last = lines.at(-1);
  if (last && last.who === who && !s.newLine) lines[lines.length - 1] = { who, text: last.text + text };
  else lines.push({ who, text: text.trimStart() });
  s.newLine = false;
  set({ captions: lines.slice(-KEEP) });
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

function finish(s: Session, message = snapshot.error) {
  if (session !== s) return;
  session = null;
  s.mic?.getTracks().forEach((t) => t.stop());
  void s.ctx.close();
  void s.out.close();
  set({ state: "ended", error: message, hearing: false });
}

/** Answer: open the session for one inquiry and start the microphone. Call it straight from the
 * click, so both audio contexts are created while the click still allows audio to start. */
export async function startTalk(id: string): Promise<void> {
  if (session) return;
  // Both contexts are created before any await: a context made after the microphone prompt has
  // no user gesture left, starts suspended, and then never runs the capture worklet.
  const out = new AudioContext({ sampleRate: 24000 });
  const ctx = new AudioContext({ sampleRate: 16000 });
  void out.resume();
  void ctx.resume();
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/inquiries/${encodeURIComponent(id)}/talk`);
  ws.binaryType = "arraybuffer";
  const s: Session = { id, ws, out, ctx, playAt: 0, sources: new Set(), newLine: false };
  session = s;
  set({ id, state: "connecting", error: "", captions: [], hearing: false });
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return play(s, e.data as ArrayBuffer);
    const ev = JSON.parse(e.data) as { type: string; text?: string; message?: string };
    if (ev.type === "connected") set({ state: "live" });
    else if (ev.type === "agent" && ev.text) caption(s, "agent", ev.text);
    else if (ev.type === "caller" && ev.text) caption(s, "caller", ev.text);
    else if (ev.type === "turn") s.newLine = true;
    else if (ev.type === "interrupt") {
      s.sources.forEach((src) => src.stop());
      s.playAt = 0;
      s.newLine = true;
    } else if (ev.type === "error") set({ error: ev.message ?? "The agent hit an error." });
  };
  ws.onclose = (e) => finish(s, e.code === 1008 ? "This conversation was already answered or has ended." : undefined);
  try {
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    if (session !== s) {
      mic.getTracks().forEach((t) => t.stop());
      return;
    }
    s.mic = mic;
    await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([CAPTURE], { type: "text/javascript" })));
    const node = new AudioWorkletNode(ctx, "capture");
    const pending = new Int16Array(CHUNK);
    let filled = 0;
    let loud = 0;
    node.port.onmessage = (e: MessageEvent<Float32Array>) => {
      const f = e.data;
      let peak = 0;
      for (let i = 0; i < f.length; i++) {
        const v = Math.max(-1, Math.min(1, f[i]));
        peak = Math.max(peak, Math.abs(v));
        pending[filled++] = v * 0x7fff;
        if (filled === CHUNK) {
          if (ws.readyState === WebSocket.OPEN) ws.send(pending.slice().buffer);
          filled = 0;
        }
      }
      // A simple level meter, so the view can show the microphone is picking you up.
      loud = peak > 0.04 ? 40 : Math.max(0, loud - 1);
      if (loud > 0 !== snapshot.hearing && session === s) set({ hearing: loud > 0 });
    };
    // Through a muted gain to the speakers: some browsers only run nodes that reach the output.
    const mute = ctx.createGain();
    mute.gain.value = 0;
    ctx.createMediaStreamSource(mic).connect(node).connect(mute).connect(ctx.destination);
    await ctx.resume();
    if (ctx.state !== "running") throw new Error("the browser kept audio paused; click Answer again");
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
