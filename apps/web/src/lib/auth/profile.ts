import { apiRequest } from "@/lib/api/client";

export type StaffRole = "admin" | "teacher";

export class StaffProfileDeniedError extends Error {
  constructor() {
    super("An active staff profile is required.");
    this.name = "StaffProfileDeniedError";
  }
}

export interface StaffProfile {
  user_id: string;
  display_name: string;
  account_status: "active" | "suspended" | "deactivated";
  roles: string[];
}

export async function getVerifiedStaffProfile(
  accessToken: string,
  signal?: AbortSignal,
): Promise<StaffProfile> {
  const profile = await apiRequest<StaffProfile>("/users/me", accessToken, {
    method: "GET",
    signal,
  });

  if (
    profile.account_status !== "active" ||
    !profile.roles.some((role) => role === "admin" || role === "teacher")
  ) {
    throw new StaffProfileDeniedError();
  }
  return profile;
}
