import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  envFile: false,
  build: {
    outDir: '../../output/personal/portal',
    emptyOutDir: true,
    rolldownOptions: { input: 'personal.html' },
  },
})
