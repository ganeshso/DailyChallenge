import type { ReactNode } from "react";

import { StaffRouteGuard } from "@/components/auth/staff-route-guard";

export default function ProtectedStaffLayout({
  children,
}: {
  children: ReactNode;
}) {
  return <StaffRouteGuard>{children}</StaffRouteGuard>;
}
