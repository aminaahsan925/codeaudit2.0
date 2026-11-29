import type { NextConfig } from "next";

import { isDevelopment, isProduction, serverEnv } from "./src/lib/env";

// Validated here, at build and server start. An invalid BACKEND_URL fails
// the build with a message naming it. A missing one falls back to the
// deployed LaunchAudit API in production (with a warning) and to
// http://localhost:8000 in development and test. See docs/deploy-vercel.md.
const { BACKEND_URL } = serverEnv();

/*
  Content Security Policy

  - script-src 'unsafe-inline': the App Router streams its RSC payload as
    inline <script> tags, and next-themes adds a small inline script that sets
    the theme class before first paint (no flash). Removing it requires a
    per-request nonce from proxy.ts, which forces every page to render
    dynamically. Revisit once pages are dynamic anyway.
  - script-src 'unsafe-eval': development only. React uses eval to rebuild
    server error stacks in the browser; production never needs it.
  - style-src 'unsafe-inline': Next.js and next/font inject inline <style>
    tags and components set inline style attributes.
  - connect-src and img-src: 'self'. The browser reaches the API, its
    screenshots and PDFs on this origin under /api/*, which the rewrite
    below proxies to BACKEND_URL. The one remote image source is Google's
    avatar host, for signed-in users' profile pictures.
  - No upgrade-insecure-requests: every source is 'self' or https already,
    and HSTS (production) keeps the page itself on https.
*/
const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDevelopment ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob: https://*.googleusercontent.com",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
  "manifest-src 'self'",
  "worker-src 'self' blob:",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: contentSecurityPolicy },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  {
    key: "Permissions-Policy",
    value:
      "camera=(), microphone=(), geolocation=(), payment=(), usb=(), browsing-topics=()",
  },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  ...(isProduction
    ? [
        {
          key: "Strict-Transport-Security",
          value: "max-age=63072000; includeSubDomains",
        },
      ]
    : []),
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  // The dev-only indicator sits bottom-right so it never covers the sidebar's
  // API status chip (bottom-left). Production builds never show it.
  devIndicators: { position: "bottom-right" },
  reactStrictMode: true,
  // Stop `next dev` from writing generated guidance files into the repo.
  agentRules: false,
  typescript: {
    // Production build type-checks app code only; tests are covered by pnpm typecheck.
    tsconfigPath: "tsconfig.build.json",
  },
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    // Same-origin API: the session cookie is first-party, so browsers that
    // block third-party cookies still keep the user signed in.
    return [{ source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` }];
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
