/** Same-origin API; never persist or include bearer credentials in error messages. */
export class ApiError extends Error {
  readonly status: number;
  /** Operator-exposable failure detail supplied by the backend error model. */
  readonly serverDetail?: string;
  constructor(status: number, serverDetail?: string) {
    super(
      // 401 details from this backend only ever say "Unauthorized"; the
      // curated credential text is clearer. Every other status prefers the
      // backend's operator-exposable detail when one was supplied, with the
      // per-status generic text as fallback.
      status === 401 ? "Operator credential rejected." : serverDetail || apiErrorMessage(status),
    );
    this.name = "ApiError";
    this.status = status;
    this.serverDetail = serverDetail;
  }
}

/** Extract the backend's public `detail` field from an error response body. */
async function readServerDetail(response: Response): Promise<string | undefined> {
  try {
    const body: unknown = await response.json();
    if (
      body !== null &&
      typeof body === "object" &&
      "detail" in body &&
      typeof (body as { detail: unknown }).detail === "string" &&
      (body as { detail: string }).detail.trim()
    )
      return (body as { detail: string }).detail;
  } catch {
    // A missing or non-JSON error body leaves the status-based message.
  }
  return undefined;
}

function apiErrorMessage(status: number): string {
  switch (status) {
    case 400:
    case 422:
      return "The request was rejected. Check the field requirements and limits before submitting again.";
    case 401:
      return "Operator credential rejected.";
    case 403:
      return "Operator access is disabled or denied.";
    case 404:
      return "This item is no longer available. Refresh and check the selected item.";
    case 409:
      return "The command conflicts with the current state, revision or capacity. Refresh and inspect before changing the draft.";
    case 408:
      return "The request timed out. Its outcome is unconfirmed; inspect the ledger before sending another command.";
    case 429:
      return "Too many requests. Wait, then inspect the current state before submitting again.";
    default:
      return status >= 500
        ? "The service could not confirm the request. Check backend health and inspect the ledger before sending another command."
        : "Request failed (HTTP " +
            status +
            "). Inspect the current state before submitting again.";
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
  if (!response.ok) throw new ApiError(response.status, await readServerDetail(response));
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
  return request<import("../types/operator").Health>("/health", undefined, undefined, signal);
}

export function describeError(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : "Connection unavailable or response invalid. Check backend health.";
}
