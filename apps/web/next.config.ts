import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Enable standalone output for Docker deployment.
  // The .next/standalone folder includes everything needed to run the server
  // without installing node_modules in the production image.
  output: "standalone",
};

export default nextConfig;
