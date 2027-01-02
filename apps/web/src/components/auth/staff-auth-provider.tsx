"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { Session } from "@supabase/supabase-js";

import { ApiError } from "@/lib/api/client";
import {
  getVerifiedStaffProfile,
  StaffProfileDeniedError,
  type StaffProfile,
  type StaffRole,
} from "@/lib/auth/profile";
import { getSupabaseBrowserClient } from "@/lib/auth/supabase-browser";

export type StaffAuthStatus =
  | "checking"
  | "anonymous"
  | "authorized"
  | "forbidden"
  | "unavailable"
  | "signout-failed"
  | "misconfigured";

interface StaffAuthContextValue {
  status: StaffAuthStatus;
  profile: StaffProfile | null;
  roles: StaffRole[];
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  retry: () => void;
}

const StaffAuthContext = createContext<StaffAuthContextValue | null>(null);

export function StaffAuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<StaffAuthStatus>("checking");
  const [profile, setProfile] = useState<StaffProfile | null>(null);
  const [roles, setRoles] = useState<StaffRole[]>([]);
  const authorizeRef = useRef<(session: Session | null) => void>(
    () => undefined,
  );
  const retryAuthorizationRef = useRef<() => void>(() => undefined);
  const client = useMemo(() => getSupabaseBrowserClient(), []);

  useEffect(() => {
    if (!client) {
      return;
    }

    let active = true;
    let revision = 0;
    let controller: AbortController | null = null;

    const authorize = (session: Session | null) => {
      const requestRevision = ++revision;
      controller?.abort();
      controller = null;
      setProfile(null);
      setRoles([]);

      if (!session?.access_token) {
        setStatus("anonymous");
        return;
      }

      const requestController = new AbortController();
      controller = requestController;
      setStatus("checking");

      void getVerifiedStaffProfile(
        session.access_token,
        requestController.signal,
      )
        .then((nextProfile) => {
          if (!active || requestRevision !== revision) return;
          setProfile(nextProfile);
          setRoles(
            nextProfile.roles.filter(
              (role): role is StaffRole =>
                role === "admin" || role === "teacher",
            ),
          );
          setStatus("authorized");
        })
        .catch((error: unknown) => {
          if (!active || requestRevision !== revision) return;
          if (error instanceof DOMException && error.name === "AbortError")
            return;

          setProfile(null);
          setRoles([]);
          if (error instanceof ApiError && error.kind === "unauthenticated") {
            authorizeRef.current(null);
            void client.auth.signOut({ scope: "local" }).catch(() => undefined);
          } else if (
            error instanceof StaffProfileDeniedError ||
            (error instanceof ApiError && error.kind === "forbidden")
          ) {
            setStatus("forbidden");
          } else {
            setStatus("unavailable");
          }
        });
    };

    authorizeRef.current = authorize;
    retryAuthorizationRef.current = () => {
      const expectedRevision = revision;
      setStatus("checking");
      void client.auth.getSession().then(({ data: sessionData, error }) => {
        if (!active || expectedRevision !== revision) return;
        if (error) setStatus("unavailable");
        else authorize(sessionData.session);
      });
    };
    const { data } = client.auth.onAuthStateChange((_event, session) => {
      const eventRevision = ++revision;
      controller?.abort();
      controller = null;
      setProfile(null);
      setRoles([]);
      setStatus(session?.access_token ? "checking" : "anonymous");
      // Auth SDK callbacks must not wait on another auth operation.
      window.setTimeout(() => {
        if (active && eventRevision === revision) authorize(session);
      }, 0);
    });

    void client.auth.getSession().then(({ data: sessionData, error }) => {
      if (!active || revision > 0) return;
      if (error) {
        setStatus("unavailable");
        return;
      }
      authorize(sessionData.session);
    });

    return () => {
      active = false;
      revision += 1;
      controller?.abort();
      authorizeRef.current = () => undefined;
      retryAuthorizationRef.current = () => undefined;
      data.subscription.unsubscribe();
    };
  }, [client]);

  const signIn = useCallback(async (email: string, password: string) => {
    const authClient = getSupabaseBrowserClient();
    if (!authClient) throw new Error("Authentication is not configured.");

    const { error } = await authClient.auth.signInWithPassword({
      email: email.trim(),
      password,
    });
    if (error) {
      throw new Error(
        "Sign in failed. Check your email and password, then try again.",
      );
    }
  }, []);

  const signOut = useCallback(async () => {
    const authClient = getSupabaseBrowserClient();
    authorizeRef.current(null);
    if (!authClient) return;

    try {
      const { error } = await authClient.auth.signOut({ scope: "local" });
      if (error) throw error;
      authorizeRef.current(null);
    } catch {
      // Invalidate any queued SIGNED_OUT callback from the failed attempt.
      authorizeRef.current(null);
      setStatus("signout-failed");
      throw new Error("Sign out could not be confirmed. Please try again.");
    }
  }, []);

  const retry = useCallback(() => {
    const authClient = getSupabaseBrowserClient();
    if (!authClient) {
      setStatus("misconfigured");
      return;
    }
    retryAuthorizationRef.current();
  }, []);

  const value = useMemo(
    () => ({
      status: client ? status : "misconfigured",
      profile: client ? profile : null,
      roles: client ? roles : [],
      signIn,
      signOut,
      retry,
    }),
    [client, status, profile, roles, signIn, signOut, retry],
  );

  return (
    <StaffAuthContext.Provider value={value}>
      {children}
    </StaffAuthContext.Provider>
  );
}

export function useStaffAuth(): StaffAuthContextValue {
  const context = useContext(StaffAuthContext);
  if (!context)
    throw new Error("useStaffAuth must be used within StaffAuthProvider.");
  return context;
}
