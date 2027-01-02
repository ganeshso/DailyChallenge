"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useStaffAuth } from "@/components/auth/staff-auth-provider";
import type { StaffProfile, StaffRole } from "@/lib/auth/profile";

interface NavItem {
  label: string;
  href?: string;
  available?: boolean;
  story?: string;
  adminOnly?: boolean;
}

const navItems: NavItem[] = [
  { label: "Dashboard", href: "/staff", available: true },
  { label: "Learning Management", story: "DC-92" },
  { label: "Question Bank", story: "DC-93" },
  { label: "Challenges and schedules", story: "DC-93" },
  { label: "Reports", story: "DC-94" },
  { label: "Administration", story: "DC-92", adminOnly: true },
];

export function StaffApplicationShell({
  children,
  profile,
  roles,
}: {
  children: React.ReactNode;
  profile: StaffProfile;
  roles: StaffRole[];
}) {
  const [navigationOpen, setNavigationOpen] = useState(false);
  const [signOutError, setSignOutError] = useState(false);
  const { signOut } = useStaffAuth();
  const primaryRole = roles.includes("admin") ? "Admin" : "Teacher";

  useEffect(() => {
    if (!navigationOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNavigationOpen(false);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [navigationOpen]);

  const handleSignOut = async () => {
    setSignOutError(false);
    try {
      await signOut();
    } catch {
      setSignOutError(true);
    }
  };

  return (
    <div className="min-h-screen bg-muted/45">
      <a
        className="sr-only z-50 rounded-md bg-card px-4 py-2 text-foreground focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:outline-2 focus:outline-primary"
        href="#staff-main"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-20 flex min-h-16 items-center justify-between border-b bg-card px-4 sm:px-6">
        <div className="flex items-center gap-3">
          <button
            aria-controls="staff-navigation"
            aria-expanded={navigationOpen}
            aria-label={navigationOpen ? "Close navigation" : "Open navigation"}
            className="grid size-10 place-items-center rounded-lg border font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary md:hidden"
            onClick={() => setNavigationOpen((open) => !open)}
            type="button"
          >
            <span aria-hidden="true">{navigationOpen ? "×" : "☰"}</span>
          </button>
          <Link
            className="rounded-md font-bold tracking-tight focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-primary"
            href="/staff"
          >
            Daily Challenge{" "}
            <span className="font-normal text-foreground/60">Staff</span>
          </Link>
        </div>
        <div className="flex items-center gap-3 sm:gap-5">
          <p className="max-w-32 truncate text-sm font-semibold sm:hidden">
            {profile.display_name}
          </p>
          <div className="hidden text-right sm:block">
            <p className="text-sm font-semibold">{profile.display_name}</p>
            <p className="text-xs text-foreground/60">{primaryRole}</p>
          </div>
          <button
            className="rounded-lg border px-3 py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            onClick={() => void handleSignOut()}
            type="button"
          >
            Sign out
          </button>
        </div>
      </header>

      <div className="mx-auto flex min-h-[calc(100vh-4rem)] max-w-[1600px]">
        <aside
          className={`${navigationOpen ? "block" : "hidden"} fixed inset-x-0 top-16 z-10 border-b bg-card p-4 shadow-lg md:static md:block md:w-64 md:shrink-0 md:border-r md:border-b-0 md:p-5 md:shadow-none`}
          id="staff-navigation"
        >
          <nav aria-label="Staff navigation">
            <p className="mb-3 px-3 text-xs font-bold tracking-wide text-foreground/55 uppercase">
              Workspace
            </p>
            <ul className="space-y-1">
              {navItems
                .filter((item) => !item.adminOnly || roles.includes("admin"))
                .map((item) => (
                  <li key={item.label}>
                    {item.available && item.href ? (
                      <Link
                        aria-current="page"
                        className="block rounded-xl bg-secondary px-3 py-2.5 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                        href={item.href}
                        onClick={() => setNavigationOpen(false)}
                      >
                        {item.label}
                      </Link>
                    ) : (
                      <div
                        aria-disabled="true"
                        className="flex items-center justify-between gap-3 rounded-xl px-3 py-2.5 text-foreground/65"
                      >
                        <span>{item.label}</span>
                        <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 text-[0.68rem] font-semibold">
                          {item.story}
                        </span>
                      </div>
                    )}
                  </li>
                ))}
            </ul>
          </nav>
          <section
            aria-labelledby="upcoming-work-title"
            className="mt-8 rounded-2xl border bg-background p-4"
          >
            <h2 className="text-sm font-bold" id="upcoming-work-title">
              More staff tools are planned
            </h2>
            <p className="mt-2 text-sm leading-6 text-foreground/65">
              Learning, questions, scheduling, and reports will arrive in later
              stories. This shell does not enable those workflows yet.
            </p>
          </section>
        </aside>

        <main
          className="min-w-0 flex-1 px-4 py-7 sm:px-8 sm:py-9"
          id="staff-main"
          tabIndex={-1}
        >
          <div className="mx-auto max-w-6xl">
            {signOutError ? (
              <p
                className="mb-5 rounded-xl border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900"
                role="alert"
              >
                Sign out could not be confirmed. The protected workspace has
                been hidden.
              </p>
            ) : null}
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
