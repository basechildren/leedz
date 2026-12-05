// Shapes of the JSON returned by the LeadPulse API.

export type Input = {
  property_id: string;
  message: string;
  source_id: string;
  reply_to: string;
  name?: string;
  phone?: string;
  budget?: string;
  move_in?: string;
  talk?: boolean;
  load_run?: string;
};
export type Answer = {
  question: string;
  quote: string;
  document: string;
  page: number | "";
  url: string;
  section?: string;
  section_number?: string;
  citation?: string;
  score?: number;
  chunk_id?: string;
  version?: string;
  asked?: string;
  source?: "manager" | "profile" | "privacy" | "photos";
};
export type OpenQuestion = {
  question: string;
  asked: string;
  kind:
    | "negotiation"
    | "lease_change"
    | "instruction"
    | "not_in_documents"
    | "partial"
    | "tenant_privacy"
    | "profile_needed"
    | "tour_request"
    | "conflict"
    | "";
  reason: string;
};
export type Resolved = { question: string; answer: string; at: number; follow_up: string };
export type Result = {
  fields: Record<string, string | null>;
  answers: Answer[];
  review: string[];
  open?: OpenQuestion[];
  resolved?: Resolved[];
  callback?: { asked: string[]; done?: { by: string; at: number; note: string } };
};
export type FollowUp = {
  id: string;
  answers: { question: string; answer: string }[];
  recipient: string;
  subject: string;
  body: string;
  mode: string;
  status: string;
  started: number;
  reason?: string;
};
export type Delivery = {
  subject: string;
  body: string;
  recipient: string;
  status: string;
  mode: string;
  provider_id?: string;
  reason?: string;
  started?: number;
  attachments?: { id: string; name: string }[];
};
export type Inquiry = {
  id: string;
  input: Input;
  created: number;
  dispatched?: number;
  claimed?: number;
  completed: number | null;
  generation: number;
  outbox: string;
  lease_until: number;
  last_error?: string;
  state: string;
  deliveries: Record<string, Delivery>;
  result: Result | null;
  followups?: Record<string, FollowUp>;
  call?: {
    status?: string;
    phone?: string;
    reason?: string;
    duration?: string;
    started?: number;
    ended?: number;
    answered?: boolean;
    queued?: number | null; // first pass, before the session (the email pass overwrites the top-level times)
    claimed?: number | null;
    activity?: "agent" | "caller" | "processing" | "listening" | null;
    transcript?: { who: string; text: string; at?: number }[];
    turns?: { question: string; review: string[] }[];
  };
  intake?: { via: "push" | "poll"; received: number | null; noticed: number };
};
export type Config = {
  properties: Record<string, string>;
  profile: string;
  model: string;
  example: string;
  emulators?: boolean;
  gmail?: boolean;
  load?: { max: number; questions: string[] };
  voice?: "browser" | "off";
};
export type Sample = {
  file: string;
  persona: string;
  property: string;
  reply_to: string;
  message: string;
};
export type DocumentInfo = { slug: string; title: string; pages: number; url: string };

export type ServiceState = "operational" | "degraded" | "down" | "not_configured" | "warming_up";
export type Tick = { t: number; state: ServiceState; ms: number; detail: string };
export type ServiceStatus = {
  id: string;
  name: string;
  description: string;
  state: ServiceState;
  ms: number | null;
  detail: string;
  slow_ms: number;
  uptime: number | null;
  history: Tick[];
};
export type Incident = {
  service: string;
  name: string;
  state: ServiceState;
  start: number;
  end: number | null;
  minutes: number;
};
export type StatusReport = {
  overall: "operational" | "degraded" | "partial_outage" | "major_outage";
  started: number;
  interval: number;
  window: number;
  degraded_ms: number;
  groups: { name: string; services: ServiceStatus[] }[];
  incidents: Incident[];
};

export type Percentiles = { n: number; p50?: number; p95?: number; p99?: number; max?: number };
export type LoadMetrics = {
  run: string;
  accepted: number;
  completed: number;
  failed: number;
  escalated: number;
  in_flight: number;
  retried: number;
  elapsed_s: number;
  throughput_per_s: number;
  e2e_ms: Percentiles | null;
  stages: (Percentiles & { name: string })[];
  series: { t: number; ms: number }[];
  info: LoadRunInfo | null;
  cost?: CostEstimate;
};
/** Estimated cost from list prices; see src/leadpulse/loadtest.py for the price table. */
export type CostEstimate = {
  services: { id: string; name: string; usage: string; usd: number }[];
  total_usd: number;
  per_inquiry_usd: number;
};
export type Spend = {
  runs: number;
  inquiries: number;
  services: Record<string, { name: string; usd: number }>;
  total_usd: number;
};
export type LoadRunInfo = {
  run: string;
  size: number;
  source: "api" | "gmail";
  label: string;
  workers: number | null;
  pinned?: boolean; // false: an autoscaling tier of up to `workers` instances
  group: string | null;
  setup: Record<string, string>;
  started: number;
};
export type WorkerTier = {
  backend: "cloud run" | "docker compose" | null;
  choices: number[];
  current: { platform: string | null; workers: number | null; pinned?: boolean; min?: number; max?: number; error?: string };
  override: { workers: number; at: number } | null;
};
