// Shapes of the JSON returned by the LeadPulse API.

export type Input = {
  property_id: string;
  message: string;
  source_id: string;
  reply_to: string;
};
export type Answer = {
  question: string;
  quote: string;
  document: string;
  page: number;
  url: string;
  section?: string;
  score?: number;
  chunk_id?: string;
};
export type Result = {
  fields: Record<string, string | null>;
  answers: Answer[];
  review: string[];
};
export type Delivery = {
  subject: string;
  body: string;
  recipient: string;
  status: string;
  mode: string;
  provider_id?: string;
  reason?: string;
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
};
export type Config = {
  properties: Record<string, string>;
  profile: string;
  delivery: string;
  model: string;
  example: string;
  emulators?: boolean;
  cache?: string;
  git_sha?: string;
};
export type Sample = { file: string; persona: string; property: string };
export type ServiceHealth = { name: string; ok: boolean; detail: string; ms: number };
