export type ApiErrorKind =
  "unauthenticated" | "forbidden" | "unavailable" | "request";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly kind: ApiErrorKind,
  ) {
    super(messageForStatus(status));
    this.name = "ApiError";
  }
}

function messageForStatus(status: number): string {
  if (status === 401) return "Your session has expired. Sign in again.";
  if (status === 403)
    return "Your account does not have access to this content.";
  if (status === 503)
    return "The service is temporarily unavailable. Try again shortly.";
  return "The request could not be completed.";
}

export function apiBasePath(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim() || "/api/v1";
  if (
    !configured.startsWith("/") ||
    configured.startsWith("//") ||
    configured.includes("?") ||
    configured.includes("#")
  ) {
    throw new Error("The API base must be a same-origin path.");
  }
  return configured.replace(/\/$/, "");
}

export async function apiRequest<T>(
  path: string,
  accessToken: string,
  init: RequestInit = {},
): Promise<T> {
  if (!accessToken) {
    throw new ApiError(401, "unauthenticated");
  }
  if (!path.startsWith("/") || path.startsWith("//")) {
    throw new Error("API paths must be same-origin absolute paths.");
  }

  const basePath = apiBasePath();
  const url = new URL(`${basePath}${path}`, window.location.origin);
  if (
    url.origin !== window.location.origin ||
    !url.pathname.startsWith(`${basePath}/`)
  ) {
    throw new Error(
      "API requests must remain on the configured application origin.",
    );
  }

  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${accessToken}`);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(url, {
    ...init,
    headers,
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer",
  });

  if (!response.ok) {
    const kind: ApiErrorKind =
      response.status === 401
        ? "unauthenticated"
        : response.status === 403
          ? "forbidden"
          : response.status === 503
            ? "unavailable"
            : "request";
    throw new ApiError(response.status, kind);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}
