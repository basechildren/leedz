// Display helpers shared by the console components.

export const states: Record<string, string> = {
  RECEIVED: "Received",
  PROCESSING: "Processing",
  ANSWERED: "Answered",
  ESCALATED: "Needs review",
  FAILED: "Failed",
};

export const clock = (n: number) =>
  new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(n * 1000);
