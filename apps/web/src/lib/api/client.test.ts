import { afterEach, describe, expect, it, vi } from "vitest";

import { apiRequest } from "@/lib/api/client";

afterEach(() => vi.unstubAllGlobals());

describe("same-origin API client", () => {
  it("attaches the bearer token only to the configured same-origin API path and disables caching", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ user_id: "profile-id" }), {
        status: 200,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await apiRequest<{ user_id: string }>(
      "/users/me",
      "access-token",
    );

    expect(result.user_id).toBe("profile-id");
    const [requestUrl, requestOptions] = fetchMock.mock.calls[0] as [
      URL,
      RequestInit,
    ];
    expect(String(requestUrl)).toBe("http://localhost:3000/api/v1/users/me");
    expect(requestOptions).toMatchObject({
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
    });
    expect(new Headers(requestOptions.headers).get("Authorization")).toBe(
      "Bearer access-token",
    );
  });

  it.each([
    [401, "unauthenticated"],
    [403, "forbidden"],
    [503, "unavailable"],
  ] as const)("maps HTTP %i to a safe %s error", async (status, kind) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("internal details", { status })),
    );

    await expect(apiRequest("/users/me", "access-token")).rejects.toMatchObject(
      {
        status,
        kind,
      },
    );
  });

  it("rejects absolute or protocol-relative API paths", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      apiRequest("//untrusted.example/data", "access-token"),
    ).rejects.toThrow("same-origin");
    await expect(
      apiRequest("https://untrusted.example/data", "access-token"),
    ).rejects.toThrow("same-origin");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects path traversal outside the configured API prefix", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      apiRequest("/../../staff/sign-in", "access-token"),
    ).rejects.toThrow("configured application origin");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
