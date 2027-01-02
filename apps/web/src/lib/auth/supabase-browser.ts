"use client";

import { createClient, type SupabaseClient } from "@supabase/supabase-js";

let browserClient: SupabaseClient | null = null;

export function getSupabaseBrowserClient(): SupabaseClient | null {
  const url = process.env.NEXT_PUBLIC_SUPABASE_URL?.trim();
  const anonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY?.trim();

  if (!url || !anonKey) {
    return null;
  }

  if (!browserClient) {
    try {
      const parsed = new URL(url);
      const localHosts = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);
      if (
        parsed.username ||
        parsed.password ||
        !["", "/"].includes(parsed.pathname) ||
        parsed.search ||
        parsed.hash ||
        (parsed.protocol !== "https:" &&
          !(parsed.protocol === "http:" && localHosts.has(parsed.hostname)))
      ) {
        return null;
      }
      browserClient = createClient(parsed.origin, anonKey, {
        auth: {
          autoRefreshToken: true,
          detectSessionInUrl: true,
          persistSession: true,
          flowType: "pkce",
        },
      });
    } catch {
      return null;
    }
  }

  return browserClient;
}

export function resetSupabaseBrowserClientForTests(): void {
  browserClient = null;
}
