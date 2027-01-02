"use client";

import Link from "next/link";

import { useStaffAuth } from "@/components/auth/staff-auth-provider";
import { LoadingIndicator } from "@/components/ui/async-state";

export function LoadingState({
  label = "Checking staff access",
}: {
  label?: string;
}) {
  return (
    <main className="mx-auto flex min-h-screen max-w-3xl items-center justify-center px-6">
      <LoadingIndicator label={label} />
    </main>
  );
}

export function AccessState({
  title,
  message,
  canRetry = false,
  signOutLabel = "Sign out",
}: {
  title: string;
  message: string;
  canRetry?: boolean;
  signOutLabel?: string;
}) {
  const { retry, signOut } = useStaffAuth();

  return (
    <main className="mx-auto flex min-h-screen max-w-2xl items-center justify-center px-6">
      <section
        aria-labelledby="access-state-title"
        className="w-full rounded-2xl border bg-card p-7 shadow-sm"
      >
        <h1 className="text-2xl font-bold" id="access-state-title">
          {title}
        </h1>
        <p className="mt-3 text-foreground/70">{message}</p>
        <div className="mt-6 flex flex-wrap gap-3">
          {canRetry ? (
            <button
              className="rounded-lg bg-primary px-4 py-2 font-semibold text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              onClick={retry}
              type="button"
            >
              Try again
            </button>
          ) : null}
          <button
            className="rounded-lg border px-4 py-2 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            onClick={() => void signOut().catch(() => undefined)}
            type="button"
          >
            {signOutLabel}
          </button>
          <Link
            className="rounded-lg px-4 py-2 font-semibold underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            href="/"
          >
            Public home
          </Link>
        </div>
      </section>
    </main>
  );
}
