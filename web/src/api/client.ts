/** Same-origin API; never persist or include bearer credentials in error messages. */
export class ApiError extends Error {
  readonly status: number;
  constructor(status: number) {
    super(
      status === 401
        ? "Operator credential rejected."
        : status === 403
          ? "Operator access is disabled or denied."
          : "Request failed (HTTP " + status + ").",
    );
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(
  path: string,
  token?: string,
  body?: object,
  signal?: AbortSignal,
): Promise<T> {
  const deadline = AbortSignal.timeout(20000);
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: {
      ...(token === undefined ? {} : { Authorization: "Bearer " + token }),
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
    cache: "no-store",
    credentials: "same-origin",
    redirect: "error",
  });
  if (!response.ok) throw new ApiError(response.status);
  return response.json() as Promise<T>;
}

export function operatorRequest<T = unknown>(
  token: string,
  path: string,
  body?: object,
  signal?: AbortSignal,
): Promise<T> {
  return request<T>("/api/v1/" + path, token, body, signal);
}

export function healthRequest(signal?: AbortSignal) {
  return request<import("../types/operator").Health>(
    "/health",
    undefined,
    undefined,
    signal,
  );
}

export function describeError(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : "Connection unavailable or response invalid. Check backend health.";
}
