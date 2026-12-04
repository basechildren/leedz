// Talk to an agent: streams the microphone to the API's Gemini Live session and plays its voice.
// Gemini Live takes 16 kHz 16-bit mono PCM and returns 24 kHz. One session at a time, kept outside
// React so minimizing the call view does not hang up.

export type TalkState = "idle" | "connecting" | "live" | "ended";
export type Caption = { who: "agent" | "caller"; text: string; live?: boolean };
export type AudioInputDevice = { deviceId: string; label: string };
export type Talk = {
  id: string;
  state: TalkState;
  error: string;
  captions: Caption[];
  hearing: boolean;
  agentSpeaking: boolean;
  processing: boolean;
  muted: boolean;
  devices: AudioInputDevice[];
  deviceId: string;
};
type Listener = () => void;

// An AudioWorklet in a 16 kHz context hands Float32 frames (128 samples) to the page.
const CAPTURE = `class Capture extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; }
}
registerProcessor("capture", Capture);`;
const CHUNK = 640; // 40 ms at 16 kHz per WebSocket frame, instead of one frame every 8 ms
const KEEP = 6; // caption lines kept for the view

type Segment = { start: number; end: number; level: number };

type Session = {
  id: string;
  ws: WebSocket;
  out: AudioContext;
  ctx: AudioContext;
  mic?: MediaStream;
  micSource?: MediaStreamAudioSourceNode;
  workletNode?: AudioWorkletNode;
  playAt: number;
  sources: Set<AudioBufferSourceNode>;
  segments: Segment[];
  micLevel: number;
  agentLevel: number;
  muted: boolean;
  deviceId: string;
  onDeviceChange?: () => void;
  newLine: boolean;
  lines: Caption[];
  // The agent's words arrive as text a little apart from their audio. ``said`` is all the text
  // of the agent's current line, ``line`` its index in ``lines``; it is revealed as the audio
  // that came with it plays, so captions keep pace with the voice.
  said: string;
  line: number;
  full: Map<number, string>; // every agent line's whole text, by index in ``lines``
  // Gemini transcribes the prospect only after they pause, so while they speak the browser's
  // own speech recognition shows a provisional line, replaced by Gemini's text when it comes.
  rec?: Recognition;
  recTotal?: () => number;
  recFrom: number;
  provisional: string;
  timers: Set<number>;
};

let session: Session | null = null;
let snapshot: Talk = {
  id: "",
  state: "idle",
  error: "",
  captions: [],
  hearing: false,
  agentSpeaking: false,
  processing: false,
  muted: false,
  devices: [],
  deviceId: "",
};
const listeners = new Set<Listener>();

export function audioLevels(): { mic: number; agent: number } {
  const s = session;
  if (!s) return { mic: 0, agent: 0 };
  const now = s.out.currentTime;
  while (s.segments.length && s.segments[0].end <= now) s.segments.shift();
  const active = s.segments.find((seg) => seg.start <= now && seg.end > now);
  const targetAgent = active ? active.level : 0;
  s.agentLevel += (targetAgent - s.agentLevel) * (targetAgent > s.agentLevel ? 0.45 : 0.14);
  return { mic: s.muted ? 0 : s.micLevel, agent: s.agentLevel };
}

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

function show(s: Session) {
  if (session !== s) return;
  const lines = s.provisional ? [...s.lines, { who: "caller" as const, text: s.provisional, live: true }] : s.lines;
  set({ captions: lines.filter((line) => line.text.trim()).slice(-KEEP) });
}

type Recognition = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onend: (() => void) | null;
  onerror: (() => void) | null;
  start: () => void;
  stop: () => void;
};

/** Live captions of the prospect from the browser's speech recognition, where it exists. */
function listen(s: Session) {
  const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition };
  const Engine = w.SpeechRecognition ?? w.webkitSpeechRecognition;
  if (!Engine) return;
  const rec = new Engine();
  rec.continuous = true;
  rec.interimResults = true;
  rec.lang = "en-US";
  let total = 0;
  rec.onresult = (e) => {
    total = e.results.length;
    // While the agent's voice is playing, what the browser hears is likely the agent itself.
    if (s.playAt > s.out.currentTime + 0.05) {
      s.recFrom = total;
      return;
    }
    let text = "";
    for (let i = s.recFrom; i < total; i++) text += e.results[i][0].transcript;
    s.provisional = text.trim();
    show(s);
  };
  rec.onerror = () => undefined;
  rec.onend = () => {
    // Recognition stops by itself after a while; keep it going for the whole session.
    s.recFrom = 0;
    total = 0;
    if (session === s && !s.muted) {
      try {
        rec.start();
      } catch {
        // already started
      }
    }
  };
  s.rec = rec;
  s.recTotal = () => total;
  try {
    rec.start();
  } catch {
    s.rec = undefined;
  }
}

/** The prospect's words: shown as soon as they are transcribed. */
function heard(s: Session, text: string) {
  const last = s.lines.at(-1);
  if (last && last.who === "caller" && !s.newLine) last.text += text;
  else s.lines.push({ who: "caller", text: text.trimStart() });
  s.newLine = true; // the agent's next words start a new line below this one
  // Gemini's transcript replaces the provisional line; later speech starts a fresh one.
  s.provisional = "";
  s.recFrom = s.recTotal?.() ?? 0;
  show(s);
}

/** The agent's words: kept back until the audio they belong to is playing. */
function said(s: Session, text: string) {
  if (s.provisional) {
    s.provisional = "";
    s.recFrom = s.recTotal?.() ?? 0;
  }
  if (s.line < 0 || s.newLine) {
    s.lines.push({ who: "agent", text: "" });
    s.line = s.lines.length - 1;
    s.said = "";
    s.newLine = false;
  }
  s.said += s.said ? text : text.trimStart();
  s.full.set(s.line, s.said);
  // Text that arrives after its audio is revealed when the audio queued so far has played.
  revealAt(s, s.playAt, s.said.length);
}

function revealAt(s: Session, at: number, upTo: number) {
  const line = s.line;
  const reveal = () => {
    const entry = s.lines[line];
    if (!entry) return;
    const text = (s.full.get(line) ?? "").slice(0, upTo);
    if (text.length > entry.text.length) {
      entry.text = text;
      show(s);
    }
  };
  const wait = (at - s.out.currentTime) * 1000;
  if (wait <= 15) return reveal();
  const timer = window.setTimeout(() => {
    s.timers.delete(timer);
    reveal();
  }, wait);
  s.timers.add(timer);
}

function clearReveals(s: Session) {
  s.timers.forEach((t) => window.clearTimeout(t));
  s.timers.clear();
}

function play(s: Session, buffer: ArrayBuffer) {
  if (session === s && snapshot.processing) set({ processing: false });
  const pcm = new Int16Array(buffer);
  const samples = new Float32Array(pcm.length);
  let sumSq = 0;
  for (let i = 0; i < pcm.length; i++) {
    const v = pcm[i] / 0x8000;
    samples[i] = v;
    sumSq += v * v;
  }
  const rms = samples.length ? Math.sqrt(sumSq / samples.length) : 0;
  const audio = s.out.createBuffer(1, samples.length, 24000);
  audio.copyToChannel(samples, 0);
  const src = s.out.createBufferSource();
  src.buffer = audio;
  src.connect(s.out.destination);
  s.playAt = Math.max(s.playAt, s.out.currentTime);
  const startAt = s.playAt;
  src.start(startAt);
  // The text received so far belongs to this audio or earlier: show it when this starts.
  if (s.line >= 0) revealAt(s, startAt, s.said.length);
  s.playAt += audio.duration;
  s.segments.push({ start: startAt, end: s.playAt, level: Math.min(1, rms * 4.2) });
  s.sources.add(src);
  if (session === s && !snapshot.agentSpeaking) set({ agentSpeaking: true });
  src.onended = () => {
    s.sources.delete(src);
    if (s.sources.size === 0 && session === s && snapshot.agentSpeaking) {
      set({ agentSpeaking: false });
    }
  };
}

function finish(s: Session, message = snapshot.error) {
  if (session !== s) return;
  session = null;
  clearReveals(s);
  if (s.onDeviceChange) navigator.mediaDevices?.removeEventListener("devicechange", s.onDeviceChange);
  s.rec?.stop();
  // Whatever was still held back, so every line is complete once the session is over.
  s.full.forEach((text, i) => {
    if (s.lines[i]) s.lines[i].text = text;
  });
  s.sources.forEach((src) => src.stop());
  s.sources.clear();
  s.segments = [];
  s.micSource?.disconnect();
  s.workletNode?.disconnect();
  s.mic?.getTracks().forEach((t) => t.stop());
  void s.ctx.close();
  void s.out.close();
  set({
    state: "ended",
    error: message,
    hearing: false,
    agentSpeaking: false,
    processing: false,
    muted: false,
    devices: [],
    deviceId: "",
    captions: s.lines.slice(-KEEP),
  });
}

async function refreshDevices(s: Session) {
  if (!navigator.mediaDevices?.enumerateDevices || session !== s) return;
  try {
    const all = await navigator.mediaDevices.enumerateDevices();
    if (session !== s) return;
    const inputs = all
      .filter((d) => d.kind === "audioinput")
      .map((d, i) => ({ deviceId: d.deviceId, label: d.label || `Microphone ${i + 1}` }));
    const activeId = s.mic?.getAudioTracks()[0]?.getSettings().deviceId ?? s.deviceId;
    const resolved = inputs.some((d) => d.deviceId === activeId) ? activeId : (inputs[0]?.deviceId ?? "");
    s.deviceId = resolved;
    set({ devices: inputs, deviceId: resolved });
  } catch {
    // Ignore enumerateDevices errors on restricted browsers.
  }
}

export function toggleMute(): void {
  const s = session;
  if (!s) return;
  s.muted = !s.muted;
  s.mic?.getAudioTracks().forEach((t) => {
    t.enabled = !s.muted;
  });
  if (s.muted) {
    s.micLevel = 0;
    s.provisional = "";
    try {
      s.rec?.stop();
    } catch {
      // already stopped
    }
    set({ muted: true, hearing: false });
  } else {
    try {
      s.rec?.start();
    } catch {
      // already started
    }
    set({ muted: false });
  }
}

export async function switchMic(deviceId: string): Promise<void> {
  const s = session;
  if (!s || !s.workletNode) return;
  try {
    const nextMic = await navigator.mediaDevices.getUserMedia({
      audio: {
        deviceId: deviceId ? { exact: deviceId } : undefined,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      },
    });
    if (session !== s) {
      nextMic.getTracks().forEach((t) => t.stop());
      return;
    }
    nextMic.getAudioTracks().forEach((t) => {
      t.enabled = !s.muted;
    });
    s.micSource?.disconnect();
    s.mic?.getTracks().forEach((t) => t.stop());
    s.mic = nextMic;
    s.deviceId = nextMic.getAudioTracks()[0]?.getSettings().deviceId ?? deviceId;
    s.micSource = s.ctx.createMediaStreamSource(nextMic);
    s.micSource.connect(s.workletNode);
    await refreshDevices(s);
  } catch (e) {
    if (session === s) set({ error: e instanceof Error ? `Microphone: ${e.message}` : "Could not switch microphone." });
  }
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
  const s: Session = {
    id,
    ws,
    out,
    ctx,
    playAt: 0,
    sources: new Set(),
    segments: [],
    micLevel: 0,
    agentLevel: 0,
    muted: false,
    deviceId: "",
    newLine: false,
    lines: [],
    said: "",
    line: -1,
    full: new Map(),
    timers: new Set(),
    recFrom: 0,
    provisional: "",
  };
  session = s;
  set({
    id,
    state: "connecting",
    error: "",
    captions: [],
    hearing: false,
    agentSpeaking: false,
    processing: false,
    muted: false,
    devices: [],
    deviceId: "",
  });
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return play(s, e.data as ArrayBuffer);
    const ev = JSON.parse(e.data) as { type: string; text?: string; message?: string; activity?: string | null };
    if (ev.type === "connected") set({ state: "live" });
    else if (ev.type === "activity") set({ processing: ev.activity === "processing" });
    else if (ev.type === "agent" && ev.text) {
      if (snapshot.processing) set({ processing: false });
      said(s, ev.text);
    } else if (ev.type === "caller" && ev.text) heard(s, ev.text);
    else if (ev.type === "turn") s.newLine = true;
    else if (ev.type === "interrupt") {
      // Words the agent never got to say stay off the screen.
      clearReveals(s);
      const cut = s.lines[s.line];
      if (cut) s.full.set(s.line, cut.text);
      s.sources.forEach((src) => src.stop());
      s.sources.clear();
      s.segments = [];
      s.playAt = 0;
      s.newLine = true;
      set({ agentSpeaking: false, processing: false });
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
    const workletUrl = URL.createObjectURL(new Blob([CAPTURE], { type: "text/javascript" }));
    try {
      await ctx.audioWorklet.addModule(workletUrl);
    } finally {
      URL.revokeObjectURL(workletUrl);
    }
    const node = new AudioWorkletNode(ctx, "capture");
    s.workletNode = node;
    const pending = new Int16Array(CHUNK);
    let filled = 0;
    let attackFrames = 0;
    let hangoverFrames = 0;
    node.port.onmessage = (e: MessageEvent<Float32Array>) => {
      const f = e.data;
      if (s.muted) {
        s.micLevel *= 0.7;
        attackFrames = 0;
        hangoverFrames = 0;
        for (let i = 0; i < f.length; i++) {
          pending[filled++] = 0;
          if (filled === CHUNK) {
            if (ws.readyState === WebSocket.OPEN) ws.send(pending.slice().buffer);
            filled = 0;
          }
        }
        if (snapshot.hearing && session === s) set({ hearing: false });
        return;
      }
      let sumSq = 0;
      for (let i = 0; i < f.length; i++) {
        const v = Math.max(-1, Math.min(1, f[i]));
        sumSq += v * v;
        pending[filled++] = v * 0x7fff;
        if (filled === CHUNK) {
          if (ws.readyState === WebSocket.OPEN) ws.send(pending.slice().buffer);
          filled = 0;
        }
      }
      const rms = f.length ? Math.sqrt(sumSq / f.length) : 0;
      const norm = Math.min(1, rms * 5.5);
      s.micLevel += (norm - s.micLevel) * (norm > s.micLevel ? 0.35 : 0.08);
      // Hysteresis: require ~32ms speech onset (higher during agent playback), hold ~920ms across breaths.
      const enterThreshold = s.sources.size > 0 ? 0.065 : 0.022;
      if (rms > enterThreshold) {
        attackFrames += 1;
        if (attackFrames >= 4) hangoverFrames = 115;
      } else if (rms > 0.014 && hangoverFrames > 0) {
        hangoverFrames = 115;
      } else {
        attackFrames = 0;
        if (hangoverFrames > 0) hangoverFrames -= 1;
      }
      const nextHearing = hangoverFrames > 0;
      if (nextHearing !== snapshot.hearing && session === s) set({ hearing: nextHearing });
    };
    // Through a muted gain to the speakers: some browsers only run nodes that reach the output.
    const mute = ctx.createGain();
    mute.gain.value = 0;
    s.micSource = ctx.createMediaStreamSource(mic);
    s.micSource.connect(node).connect(mute).connect(ctx.destination);
    s.onDeviceChange = () => void refreshDevices(s);
    navigator.mediaDevices?.addEventListener("devicechange", s.onDeviceChange);
    void refreshDevices(s);
    listen(s);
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

// --- Ringtone ----------------------------------------------------------------------------------
// A soft two-note chime, twice, then a pause, while the view waits for Answer. Synthesized, so
// there is no audio file to ship. A browser that has not seen a click on this page yet keeps it
// silent until the first click or key press.

let ringing: { ctx: AudioContext; timer: number; wake: () => void } | null = null;

function chime(ctx: AudioContext, at: number, freq: number) {
  for (const [mult, level] of [
    [1, 0.16],
    [2, 0.05],
    [3, 0.02],
  ] as const) {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq * mult;
    gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(level, at + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.9);
    osc.connect(gain).connect(ctx.destination);
    osc.start(at);
    osc.stop(at + 1);
  }
}

function ringOnce(ctx: AudioContext) {
  const t = ctx.currentTime + 0.05;
  // E5 then B4, twice: a calm, familiar office-phone pattern.
  [0, 0.18, 0.7, 0.88].forEach((offset, i) => chime(ctx, t + offset, i % 2 ? 493.88 : 659.25));
}

/** Start or stop the ringtone. Safe to call repeatedly. */
export function ring(on: boolean): void {
  if (on && !ringing) {
    const ctx = new AudioContext();
    const wake = () => void ctx.resume();
    window.addEventListener("pointerdown", wake);
    window.addEventListener("keydown", wake);
    void ctx.resume();
    ringOnce(ctx);
    ringing = { ctx, timer: window.setInterval(() => ringOnce(ctx), 3500), wake };
  } else if (!on && ringing) {
    window.clearInterval(ringing.timer);
    window.removeEventListener("pointerdown", ringing.wake);
    window.removeEventListener("keydown", ringing.wake);
    void ringing.ctx.close();
    ringing = null;
  }
}
