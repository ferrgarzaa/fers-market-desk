import { expect, test } from '@playwright/test'

test('dashboard streams, shows source/age/status, survives an outage, and replays', async ({ page }) => {
  await page.goto('/')

  // live path: feed badge, chart canvas, watchlist prices, data age
  await expect(page.getByTestId('feed-badge')).toContainText('FEED LIVE')
  await expect(page.getByTestId('chart').locator('canvas').first()).toBeVisible()
  await expect(page.getByTestId('watchlist')).toContainText('BTC-USD')
  await expect(page.getByTestId('data-age')).not.toHaveText('—')
  await expect(page.getByTestId('candle-state')).toContainText('PROVISIONAL')
  await page.getByTestId('tab-obs').click()
  await expect(page.getByTestId('observations')).toContainText('tick')
  await page.screenshot({ path: '../docs/evidence/e2e-live.png' })

  // interval selector re-subscribes
  await page.getByTestId('iv-5m').click()
  await expect(page.getByTestId('iv-5m')).toHaveClass(/active/)

  // unavailable-feed condition is visible
  await page.getByTestId('outage-btn').click()
  await expect(page.getByTestId('chart-banner')).toContainText('FEED UNAVAILABLE')
  await expect(page.getByTestId('feed-state')).toContainText('UNAVAILABLE')
  await page.getByTestId('tab-events').click()
  await expect(page.getByTestId('event').first()).toContainText('UNAVAILABLE')
  await page.screenshot({ path: '../docs/evidence/e2e-outage.png' })
  await page.getByTestId('outage-btn').click()
  await expect(page.getByTestId('feed-state')).toContainText('LIVE')

  // replay of stored revisions
  await page.getByTestId('replay-btn').click()
  await expect(page.getByTestId('chart-banner')).toContainText('REPLAY')
  await page.screenshot({ path: '../docs/evidence/e2e-replay.png' })
  await page.getByTestId('live-btn').click()
  await expect(page.getByTestId('chart-banner')).toHaveCount(0)
})

test('Part 4.2: SMA lines, strategy state, sim account and a backtest are visible', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('feed-badge')).toContainText('FEED LIVE')
  // indicators legend shows both SMAs with numbers
  await expect(page.getByTestId('sma-legend')).toContainText('SMA9')
  await expect(page.getByTestId('sma-legend')).toContainText('SMA21')
  await expect(page.getByTestId('sma-legend')).toContainText(/\d/)
  // strategy panel primed from stored history -> bullish or bearish (not warming up)
  await expect(page.getByTestId('strategy')).toContainText(/BULLISH|BEARISH/)
  // simulated account
  await expect(page.getByTestId('account')).toContainText('EQUITY')
  await expect(page.getByTestId('account')).toContainText('$')
  // run a backtest on the stored candles
  await page.getByTestId('run-backtest').click()
  await expect(page.getByTestId('bt-metrics')).toContainText('Return')
  await expect(page.getByTestId('bt-metrics')).toContainText('Buy & hold')
  await expect(page.getByTestId('bt-trades')).toBeVisible()
  await expect(page.getByTestId('bt-equity').locator('canvas').first()).toBeVisible()
  await page.screenshot({ path: '../docs/evidence/e2e-4.2-dashboard.png' })
  // switching interval re-renders indicators for that interval
  await page.getByTestId('iv-5m').click()
  await expect(page.getByTestId('sma-legend')).toContainText('SMA21')
})

test('Part 4.3: AI decision with checks, grounded chat, chart vision and voice (MOCK provider)', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('feed-badge')).toContainText('FEED LIVE')
  await expect(page.getByTestId('ai-provider')).toContainText('MOCK')
  // decision API through the UI: a card with status, checks and the action taken or skipped
  await page.getByTestId('ask-ai-act').click()
  const card = page.getByTestId('ai-decision').first()
  await expect(card).toContainText('proposed')
  await expect(card).toContainText(/ACCEPTED|HELD|SKIPPED|REJECTED/)
  await expect(card).toContainText(/fresh_data/)
  // chatbot
  await page.getByTestId('chat-input').fill('How is my account?')
  await page.getByTestId('chat-send').click()
  await expect(page.getByTestId('assistant')).toContainText('MOCK reply')
  // vision: the chart screenshot is sent
  await page.getByTestId('vision-btn').click()
  await expect(page.getByTestId('assistant')).toContainText('MOCK vision: received a')
  await expect(page.locator('img.thumb').first()).toBeVisible()
  // live voice with a fake microphone
  await page.getByTestId('voice-btn').click()
  await expect(page.getByTestId('voice-state')).toContainText('READY')
  await expect(page.getByTestId('assistant')).toContainText('MOCK voice: the simulated account equity is', { timeout: 15000 })
  await page.getByTestId('voice-sample').click()
  await expect(page.getByTestId('assistant')).toContainText('Sent a recorded spoken question')
  await page.screenshot({ path: '../docs/evidence/e2e-4.3-ai.png' })
  await page.getByTestId('voice-btn').click()
  await expect(page.getByTestId('voice-state')).toContainText('OFF')
})
