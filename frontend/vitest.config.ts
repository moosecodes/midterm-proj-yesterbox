import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.integration.test.tsx'],
    exclude: ['node_modules/**', 'e2e/**'],
    restoreMocks: true,
    clearMocks: true,
  },
})

