import path from "node:path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  // Local builds use next start. Docker runs the traced server with hoisted workspace dependencies.
  ...(process.env.REFACTRA_STANDALONE === "1" && {
    output: "standalone",
    outputFileTracingRoot: path.join(__dirname, "../.."),
  }),
};
export default nextConfig;
