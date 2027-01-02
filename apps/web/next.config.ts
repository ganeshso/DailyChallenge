import type { NextConfig } from "next";

function configuredApiOrigin(): string | null {
  const configured = process.env.DAILY_CHALLENGE_API_ORIGIN?.trim();
  if (!configured) return null;

  const origin = new URL(configured);
  const localHosts = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);
  if (
    origin.username ||
    origin.password ||
    origin.pathname !== "/" ||
    origin.search ||
    origin.hash ||
    (origin.protocol !== "https:" &&
      !(origin.protocol === "http:" && localHosts.has(origin.hostname)))
  ) {
    throw new Error(
      "DAILY_CHALLENGE_API_ORIGIN must be a credential-free HTTPS origin (HTTP is allowed only for loopback development).",
    );
  }
  return origin.origin;
}

const nextConfig: NextConfig = {
  async rewrites() {
    const apiOrigin = configuredApiOrigin();
    if (!apiOrigin) return [];
    return [
      {
        source: "/api/v1/:path*",
        destination: `${apiOrigin}/api/v1/:path*`,
      },
    ];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
      },
    },
  },
};

export default nextConfig;
