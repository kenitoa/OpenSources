import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Development watches static output served by the same HTTPS control plane.
// A separate HTTP dev-server origin would violate the API's origin/host binding.
export default defineConfig({
  plugins: [react()],
  build: { sourcemap: false, outDir: "dist" },
});
