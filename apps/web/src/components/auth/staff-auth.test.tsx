import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  auth: {
    getSession: vi.fn(),
    onAuthStateChange: vi.fn(),
    signInWithPassword: vi.fn(),
    signOut: vi.fn(),
  },
  routerReplace: vi.fn(),
}));

vi.mock("@/lib/auth/supabase-browser", () => ({
  getSupabaseBrowserClient: () => ({ auth: mocks.auth }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: mocks.routerReplace }),
}));

import { StaffAuthProvider } from "@/components/auth/staff-auth-provider";
import { StaffRouteGuard } from "@/components/auth/staff-route-guard";
import SignInPage from "@/app/staff/sign-in/page";

type Listener = (event: string, session: TestSession | null) => void;
interface TestSession {
  access_token: string;
  refresh_token: string;
  token_type: "bearer";
  user: { id: string; email: string };
}

let listener: Listener | null = null;

const adminProfile = {
  user_id: "admin-id",
  display_name: "A Teacher Admin",
  account_status: "active",
  roles: ["admin"],
};

const teacherProfile = {
  user_id: "teacher-id",
  display_name: "Riya Teacher",
  account_status: "active",
  roles: ["teacher"],
};

function session(token: string, id = token): TestSession {
  return {
    access_token: token,
    refresh_token: `refresh-${token}`,
    token_type: "bearer",
    user: { id, email: `${id}@example.test` },
  };
}

function emit(event: string, value: TestSession | null) {
  listener?.(event, value);
}

function response(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderGuard(content = "Protected staff content") {
  return render(
    <StaffAuthProvider>
      <StaffRouteGuard>
        <p>{content}</p>
      </StaffRouteGuard>
    </StaffAuthProvider>,
  );
}

describe("staff authentication and protected shell", () => {
  beforeEach(() => {
    listener = null;
    mocks.auth.getSession.mockResolvedValue({
      data: { session: null },
      error: null,
    });
    mocks.auth.onAuthStateChange.mockImplementation((callback: Listener) => {
      listener = callback;
      return { data: { subscription: { unsubscribe: vi.fn() } } };
    });
    mocks.auth.signInWithPassword.mockResolvedValue({ error: null });
    mocks.auth.signOut.mockResolvedValue({ error: null });
    mocks.routerReplace.mockReset();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockImplementation(() =>
          Promise.resolve(response(200, teacherProfile)),
        ),
    );
  });

  it.each([
    ["admin", adminProfile],
    ["teacher", teacherProfile],
  ])("authorizes an active %s profile from the API", async (_role, profile) => {
    vi.mocked(fetch).mockResolvedValue(response(200, profile));
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));

    expect(await screen.findByText("Protected staff content")).toBeTruthy();
    expect(screen.getAllByText(profile.display_name).length).toBeGreaterThan(0);
    const [requestUrl, requestInit] = vi.mocked(fetch).mock.calls[0];
    const profileRequestUrl = String(requestUrl);
    expect(profileRequestUrl).toContain("/api/v1/users/me");
    expect(requestInit).toMatchObject({
      cache: "no-store",
      credentials: "omit",
    });
    expect(new Headers(requestInit?.headers).get("Authorization")).toBe(
      "Bearer valid-token",
    );
    if (profile.roles.includes("admin")) {
      expect(screen.getByText("Administration")).toBeTruthy();
    } else {
      expect(screen.queryByText("Administration")).toBeNull();
    }
  });

  it("does not render protected content before profile authorization", async () => {
    let resolveRequest: ((value: Response) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            resolveRequest = resolve;
          }),
      ),
    );
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));

    await waitFor(() => expect(resolveRequest).toBeTypeOf("function"));
    expect(screen.queryByText("Protected staff content")).toBeNull();
    expect(screen.getByText("Checking staff access")).toBeTruthy();

    resolveRequest?.(response(200, teacherProfile));
    expect(await screen.findByText("Protected staff content")).toBeTruthy();
  });

  it("redirects unauthenticated visitors and keeps content hidden", async () => {
    renderGuard();
    await waitFor(() =>
      expect(mocks.routerReplace).toHaveBeenCalledWith("/staff/sign-in"),
    );
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it.each([
    [
      "missing profile",
      response(403, { detail: "An active application profile is required." }),
    ],
    [
      "inactive profile",
      response(200, { ...teacherProfile, account_status: "deactivated" }),
    ],
    ["no staff role", response(200, { ...teacherProfile, roles: [] })],
  ])(
    "denies a %s without rendering protected content",
    async (_case, deniedResponse) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(deniedResponse));
      renderGuard();
      emit("SIGNED_IN", session("not-staff"));

      expect(
        await screen.findByRole("heading", {
          name: "Staff access is not enabled",
        }),
      ).toBeTruthy();
      expect(screen.queryByText("Protected staff content")).toBeNull();
    },
  );

  it("shows a retry state when the profile API is unavailable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(response(503, { detail: "unavailable" })),
    );
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));

    expect(
      await screen.findByRole("heading", {
        name: "Unable to verify staff access",
      }),
    ).toBeTruthy();
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it("uses refreshed tokens for profile verification", async () => {
    renderGuard();
    emit("SIGNED_IN", session("old-token"));
    expect(await screen.findByText("Protected staff content")).toBeTruthy();

    emit("TOKEN_REFRESHED", session("fresh-token"));
    await waitFor(() => {
      expect(
        vi
          .mocked(fetch)
          .mock.calls.some(
            ([, init]) =>
              new Headers(init?.headers).get("Authorization") ===
              "Bearer fresh-token",
          ),
      ).toBe(true);
    });
    expect(await screen.findByText("Protected staff content")).toBeTruthy();
  });

  it("hides the authorized Admin profile while a switched Teacher is verified", async () => {
    let resolveTeacher: ((value: Response) => void) | undefined;
    vi.mocked(fetch).mockImplementationOnce(() =>
      Promise.resolve(response(200, adminProfile)),
    );
    vi.mocked(fetch).mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveTeacher = resolve;
        }),
    );
    renderGuard();
    emit("SIGNED_IN", session("admin-token", "admin-id"));

    expect(await screen.findByText("Administration")).toBeTruthy();
    await act(async () => {
      emit("SIGNED_IN", session("teacher-token", "teacher-id"));
    });

    expect(screen.queryByText("Administration")).toBeNull();
    expect(screen.queryByText("A Teacher Admin")).toBeNull();
    expect(screen.queryByText("Protected staff content")).toBeNull();
    expect(screen.getByText("Checking staff access")).toBeTruthy();

    await waitFor(() => expect(resolveTeacher).toBeTypeOf("function"));
    resolveTeacher?.(response(200, teacherProfile));
    expect(await screen.findByText("Protected staff content")).toBeTruthy();
    expect(screen.queryByText("Administration")).toBeNull();
  });

  it("opens the mobile navigation accessibly and closes it with Escape", async () => {
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));
    await screen.findByText("Protected staff content");

    const menuButton = screen.getByRole("button", { name: "Open navigation" });
    fireEvent.click(menuButton);
    expect(menuButton.getAttribute("aria-expanded")).toBe("true");

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() =>
      expect(
        screen
          .getByRole("button", { name: "Open navigation" })
          .getAttribute("aria-expanded"),
      ).toBe("false"),
    );
  });

  it("treats an expired API token as signed out", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(response(401, { detail: "unauthenticated" })),
    );
    renderGuard();
    emit("SIGNED_IN", session("expired-token"));

    await waitFor(() =>
      expect(mocks.auth.signOut).toHaveBeenCalledWith({ scope: "local" }),
    );
    await waitFor(() =>
      expect(mocks.routerReplace).toHaveBeenCalledWith("/staff/sign-in"),
    );
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it("ignores a late profile result after account switching", async () => {
    const pending: Array<(value: Response) => void> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            pending.push(resolve);
          }),
      ),
    );
    renderGuard();
    emit("SIGNED_IN", session("first-account"));
    await waitFor(() => expect(pending).toHaveLength(1));
    emit("SIGNED_IN", session("second-account"));
    await waitFor(() => expect(pending).toHaveLength(2));

    pending[1](response(200, teacherProfile));
    await waitFor(() =>
      expect(screen.getAllByText("Riya Teacher").length).toBeGreaterThan(0),
    );
    pending[0](response(200, adminProfile));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(screen.getAllByText("Riya Teacher").length).toBeGreaterThan(0);
    expect(screen.queryByText("A Teacher Admin")).toBeNull();
  });

  it("does not restore protected access from a profile request after sign-out", async () => {
    let resolveRequest: ((value: Response) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            resolveRequest = resolve;
          }),
      ),
    );
    renderGuard();
    emit("SIGNED_IN", session("pending-account"));
    await waitFor(() => expect(resolveRequest).toBeTypeOf("function"));
    emit("SIGNED_OUT", null);

    await waitFor(() =>
      expect(mocks.routerReplace).toHaveBeenCalledWith("/staff/sign-in"),
    );
    resolveRequest?.(response(200, adminProfile));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it("signs out locally and removes the protected shell", async () => {
    mocks.auth.signOut.mockImplementation(async () => {
      emit("SIGNED_OUT", null);
      return { error: null };
    });
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));
    expect(await screen.findByText("Protected staff content")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() =>
      expect(mocks.auth.signOut).toHaveBeenCalledWith({ scope: "local" }),
    );
    await waitFor(() =>
      expect(mocks.routerReplace).toHaveBeenCalledWith("/staff/sign-in"),
    );
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it("keeps content hidden and offers retry after sign out fails", async () => {
    mocks.auth.signOut
      .mockImplementationOnce(async () => {
        emit("SIGNED_OUT", null);
        return { error: new Error("internal provider details") };
      })
      .mockResolvedValueOnce({ error: null });
    renderGuard();
    emit("SIGNED_IN", session("valid-token"));
    expect(await screen.findByText("Protected staff content")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(
      await screen.findByRole("heading", {
        name: "Sign out could not be confirmed",
      }),
    ).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(screen.queryByText("Protected staff content")).toBeNull();
    expect(screen.queryByText("internal provider details")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Retry sign out" }));
    await waitFor(() => expect(mocks.auth.signOut).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(mocks.routerReplace).toHaveBeenCalledWith("/staff/sign-in"),
    );
    expect(screen.queryByText("Protected staff content")).toBeNull();
  });

  it("submits credentials through Supabase Auth without assigning a role", async () => {
    render(
      <StaffAuthProvider>
        <SignInPage />
      </StaffAuthProvider>,
    );
    await screen.findByRole("heading", { name: "Sign in" });
    fireEvent.change(screen.getByLabelText("Email"), {
      target: { value: "teacher@example.test" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "example-password" },
    });
    await waitFor(() => expect(listener).toBeTypeOf("function"));
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() =>
      expect(mocks.auth.signInWithPassword).toHaveBeenCalledWith({
        email: "teacher@example.test",
        password: "example-password",
      }),
    );
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
  });
});
