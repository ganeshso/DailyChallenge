"use client";

import { useEffect, type ReactNode } from "react";
import { useRouter } from "next/navigation";

import { AccessState, LoadingState } from "@/components/auth/auth-states";
import { useStaffAuth } from "@/components/auth/staff-auth-provider";
import { StaffApplicationShell } from "@/components/layout/staff-application-shell";

export function StaffRouteGuard({ children }: { children: ReactNode }) {
  const router = useRouter();
  const { status, profile, roles } = useStaffAuth();

  useEffect(() => {
    if (status === "anonymous") router.replace("/staff/sign-in");
  }, [router, status]);

  if (status === "checking" || status === "anonymous") {
    return <LoadingState />;
  }
  if (status === "misconfigured") {
    return (
      <AccessState
        message="Staff sign-in is not configured for this environment. Check the public Supabase settings."
        title="Staff access is unavailable"
      />
    );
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
        message="The staff profile service could not be reached. Protected content stays hidden until access can be verified."
        title="Unable to verify staff access"
      />
    );
  }
  if (status === "signout-failed") {
    return (
      <AccessState
        message="The session could not be cleared. Protected content remains hidden. Try again to complete sign out."
        signOutLabel="Retry sign out"
        title="Sign out could not be confirmed"
      />
    );
  }
  if (!profile || roles.length === 0) return <LoadingState />;

  return (
    <StaffApplicationShell profile={profile} roles={roles}>
      {children}
    </StaffApplicationShell>
  );
}
