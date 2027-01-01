import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // "npm run dev" shows changes at once. It needs server.py running for the data.
  server: { proxy: { '/api': 'http://localhost:8080' } },
});
