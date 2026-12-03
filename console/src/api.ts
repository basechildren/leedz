// Minimal fetch wrapper: returns JSON or throws the API's error detail.

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === "string"
        ? body.detail
        : Array.isArray(body.detail) && typeof body.detail[0]?.msg === "string"
          ? body.detail[0].msg
        : "Request failed (" + response.status + ").",
    );
  }
  return response.json();
}
