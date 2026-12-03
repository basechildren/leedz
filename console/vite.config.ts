import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
// LEADPULSE_API points the dev server at another API, e.g. one started from a worktree.
const api = process.env.LEADPULSE_API ?? "http://127.0.0.1:8010";
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": { target: api, ws: true }, "/ops": api },
  },
});
