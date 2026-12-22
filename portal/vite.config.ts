import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { viteSingleFile } from 'vite-plugin-singlefile';

// One HTML file: it can be opened from disk or served by anything, and needs no other host.
export default defineConfig({
  plugins: [react(), viteSingleFile()],
});
