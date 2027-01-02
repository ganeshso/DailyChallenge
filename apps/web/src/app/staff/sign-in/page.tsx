"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { AccessState, LoadingState } from "@/components/auth/auth-states";
import { useStaffAuth } from "@/components/auth/staff-auth-provider";

export default function StaffSignInPage() {
  const router = useRouter();
  const { status, signIn } = useStaffAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");

  useEffect(() => {
    if (status === "authorized") router.replace("/staff");
  }, [router, status]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError("");
    setSubmitting(true);
    try {
      await signIn(email, password);
    } catch (error) {
      setFormError(
        error instanceof Error
          ? error.message
          : "Sign in failed. Check your email and password, then try again.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  if (status === "checking" || status === "authorized") {
    return <LoadingState label="Checking your staff session" />;
  }
  if (status === "forbidden") {
    return (
      <AccessState
        message="This account does not have an active Admin or Teacher profile. Contact an administrator if you believe this is incorrect."
        title="Staff access is not enabled"
      />
    );
  }
  if (status === "unavailable") {
    return (
      <AccessState
        canRetry
        message="The profile service could not be reached. Try again when the service is available."
        title="Unable to verify staff access"
      />
    );
  }
  if (status === "misconfigured") {
    return (
      <AccessState
        message="Staff sign-in is not configured for this environment. Check the public Supabase settings."
        title="Staff sign-in is unavailable"
      />
    );
  }

  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-12">
      <section
        aria-labelledby="sign-in-title"
        className="w-full max-w-md rounded-3xl border bg-card p-7 shadow-sm sm:p-9"
      >
        <Link
          className="rounded-md text-sm font-semibold text-primary underline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-primary"
          href="/"
        >
          ← Public home
        </Link>
        <p className="mt-8 text-sm font-bold tracking-wide text-primary uppercase">
          Daily Challenge staff
        </p>
        <h1
          className="mt-2 text-3xl font-bold tracking-tight"
          id="sign-in-title"
        >
          Sign in
        </h1>
        <p className="mt-3 leading-6 text-foreground/70">
          Sign in with the account assigned to your Teacher or Admin profile.
        </p>

        <form
          className="mt-7 space-y-5"
          onSubmit={(event) => void submit(event)}
        >
          {formError ? (
            <p
              className="rounded-xl border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900"
              role="alert"
            >
              {formError}
            </p>
          ) : null}
          <div>
            <label
              className="mb-1.5 block text-sm font-semibold"
              htmlFor="staff-email"
            >
              Email
            </label>
            <input
              autoComplete="username"
              className="w-full rounded-xl border bg-background px-3.5 py-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              id="staff-email"
              onChange={(event) => setEmail(event.target.value)}
              required
              type="email"
              value={email}
            />
          </div>
          <div>
            <label
              className="mb-1.5 block text-sm font-semibold"
              htmlFor="staff-password"
            >
              Password
            </label>
            <input
              autoComplete="current-password"
              className="w-full rounded-xl border bg-background px-3.5 py-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              id="staff-password"
              onChange={(event) => setPassword(event.target.value)}
              required
              type="password"
              value={password}
            />
          </div>
          <button
            className="w-full rounded-xl bg-primary px-4 py-3 font-bold text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:cursor-wait disabled:opacity-65"
            disabled={submitting}
            type="submit"
          >
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="mt-5 text-xs leading-5 text-foreground/60">
          Staff access is verified against your active application profile.
          Signing in does not assign a role.
        </p>
      </section>
    </main>
  );
}
