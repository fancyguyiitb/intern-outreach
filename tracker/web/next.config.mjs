// Production: a static export (out/) that the Python tracker serves on 127.0.0.1:8765, one process.
// `npm run dev`: hot-reloading UI on :3000 that forwards /api/* to the running Python tracker.
const isDev = process.env.NODE_ENV !== "production";
const api = process.env.TRACKER_API || "http://127.0.0.1:8765";

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: isDev ? undefined : "export",
  // separate build folders, so `npm run build` never disturbs a running `npm run dev`
  distDir: isDev ? ".next-dev" : ".next",
  trailingSlash: true,
  devIndicators: false,
  // gzip buffers the live-update stream (/api/events) when proxied: never compress, it is all local
  compress: false,
  images: { unoptimized: true },
  // trailingSlash would 308-redirect /api/stats to /api/stats/, which the Python API does not serve
  skipTrailingSlashRedirect: isDev,
  ...(isDev ? { async rewrites() { return [{ source: "/api/:path*", destination: `${api}/api/:path*` }]; } } : {}),
};

export default nextConfig;
