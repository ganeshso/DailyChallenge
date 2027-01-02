import type { ReactNode } from "react";

import { StaffAuthProvider } from "@/components/auth/staff-auth-provider";

export default function StaffLayout({ children }: { children: ReactNode }) {
  return <StaffAuthProvider>{children}</StaffAuthProvider>;
}
