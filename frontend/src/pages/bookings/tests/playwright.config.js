import { fileURLToPath } from 'node:url'
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testMatch: 'booking.browser.js',
  workers: 1,
  timeout: 25000,
  outputDir: fileURLToPath(new URL('../../../../dist/booking-test-results', import.meta.url)),
  use: {
    baseURL: 'http://localhost:5101', timezoneId: 'America/Los_Angeles',
    launchOptions: process.env.BOOKING_SINGLE_PROCESS === '1'
      ? { args: ['--single-process', '--in-process-gpu', '--disable-gpu', '--no-zygote'] } : {},
  },
  webServer: {
    command: 'npm run dev -- --host localhost',
    cwd: fileURLToPath(new URL('../../../../', import.meta.url)),
    url: 'http://localhost:5101/bookings',
    reuseExistingServer: true,
  },
})
