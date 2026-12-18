import type { NextConfig } from "next";

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "SAMEORIGIN" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin-allow-popups" },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
];

const nextConfig: NextConfig = {
  // Docker/Linux uses the minimal standalone server. Windows cannot create
  // pnpm's traced symlinks without developer privileges, so local verification
  // keeps the regular production output.
  output: process.platform === "win32" ? undefined : "standalone",
  poweredByHeader: false,
  async headers() {
    return [{ source: "/(.*)", headers: securityHeaders }];
  },
  async rewrites() {
    const localApi = process.env.RES_CONNECT_API_PROXY;
    return localApi
      ? [{ source: "/api/:path*", destination: `${localApi}/api/:path*` }]
      : [];
  },
};

export default nextConfig;
