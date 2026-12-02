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
};
export type Inquiry = {
  id: string;
  input: Input;
  created: number;
  completed: number | null;
  generation: number;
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
};
