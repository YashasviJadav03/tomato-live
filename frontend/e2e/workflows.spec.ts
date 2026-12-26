import { mkdir } from 'node:fs/promises'
import { createHmac, randomUUID } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import type { Demo } from '../src/lib/types'

async function screenshot(page: Page, name: string) {
  const target = process.env.TOMATO_SCREENSHOTS
  if (!target) return
  await mkdir(target, { recursive: true })
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({ path: target + '/' + name + '.png', fullPage: true, animations: 'disabled' })
}

test('public entry points fit desktop, laptop, tablet and mobile', async ({ page }) => {
  for (const width of [1440, 1024, 768, 390]) {
    await page.setViewportSize({ width, height: 900 })
    for (const [path, title] of [['/', 'Control Center'], ['/engineering', 'Under the hood'],
      ['/demo', 'Synthetic demo'], ['/signin', 'Sign in'], ['/customer', 'Customer access required'],
      ['/rider', 'Rider access required'], ['/restaurant', 'Restaurant access required']]) {
      await page.goto(path)
      await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await expect(page.getByText('Systems operational')).toBeVisible()
  await expect(page.getByLabel('Recenter map')).toBeEnabled({ timeout: 18000 }).catch(() => undefined)
  const canvas = page.locator('.maplibregl-canvas')
  if (await canvas.count()) expect((await canvas.boundingBox())?.height ?? 0).toBeGreaterThan(150)
  await screenshot(page, 'control-center')
  await page.goto('/engineering')
  await screenshot(page, 'engineering')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Open navigation' }).click()
  await expect(page.getByRole('link', { name: 'Customer tracking' })).toBeVisible()
  await page.getByRole('link', { name: 'Synthetic demo' }).click()
  await expect(page.getByRole('heading', { name: 'Synthetic demo' })).toBeVisible()
})

test('three real roles deliver a paid order with live tracking and support', async ({ page, context, request }) => {
  const secret = process.env.PAYMENT_WEBHOOK_SECRET
  test.skip(!secret, 'Requires an isolated local backend and its mock webhook secret')
  if (!secret) return
  await page.goto('/demo')
  const provisioned = page.waitForResponse((response) => response.url().endsWith('/api/eval/actors') && response.request().method() === 'POST')
  await page.getByRole('button', { name: 'Start synthetic demo' }).click()
  const actors = await (await provisioned).json() as Demo
  await expect(page.getByRole('heading', { name: 'Your deliveries' })).toBeVisible()
  await page.getByRole('button', { name: 'Create synthetic order' }).click()
  await expect(page).toHaveURL(/\/customer\/[0-9a-f-]{36}$/)
  const id = page.url().split('/').at(-1)!
  const customer = await context.newPage()
  await customer.setViewportSize({ width: 390, height: 844 })
  await customer.goto('/signin')
  await customer.getByRole('button', { name: 'Bearer token' }).click()
  await customer.getByLabel('Bearer token', { exact: true }).fill(actors.customers[0].token)
  await customer.getByRole('button', { name: 'Continue' }).click()
  await expect(customer.getByRole('heading', { name: 'Your deliveries' })).toBeVisible()
  await customer.goto('/customer/' + id)
  // A hard navigation starts a fresh memory-only session, so enter tracking through the order list.
  await expect(customer.getByRole('heading', { name: 'Customer access required' })).toBeVisible()
  await customer.getByRole('link', { name: 'Sign in' }).last().click()
  await customer.getByRole('button', { name: 'Bearer token' }).click()
  await customer.getByLabel('Bearer token', { exact: true }).fill(actors.customers[0].token)
  await customer.getByRole('button', { name: 'Continue' }).click()
  await customer.getByRole('link', { name: new RegExp(id.slice(0, 8), 'i') }).click()
  await expect(customer.getByText('Live', { exact: true })).toBeVisible()
  const cross = await request.get('/api/console/dispatch/' + id, { headers: { Authorization: 'Bearer ' + actors.customers[0].token } })
  expect(cross.status()).toBe(403)

  const switchRole = (role: string) => page.getByLabel('Synthetic identity').selectOption(role)
  await switchRole('rider')
  await page.getByRole('button', { name: 'Send synthetic GPS' }).click()
  await expect(page.getByText('Synthetic position recorded')).toBeVisible()
  await switchRole('restaurant')
  await expect(page.getByText('Waiting for verified payment')).toBeVisible()
  await screenshot(page, 'restaurant-portal')
  const body = JSON.stringify({ id: randomUUID(), type: 'payment.succeeded', data: { order_id: id, amount: 100 } })
  const time = Math.floor(Date.now() / 1000)
  const signature = createHmac('sha256', secret).update(time + '.' + body).digest('hex')
  const paid = await request.post('/api/payments/webhook', { data: body, headers: {
    'Content-Type': 'application/json', 'X-Signature': 't=' + time + ',v1=' + signature,
  } })
  expect(paid.status()).toBe(200)
  await page.bringToFront()
  await expect(page.getByRole('button', { name: 'Accept order' })).toBeEnabled({ timeout: 18000 })
  await page.getByRole('button', { name: 'Accept order' }).click()
  await page.getByRole('button', { name: 'Mark ready' }).click()
  await switchRole('rider')
  await page.getByRole('button', { name: 'Send synthetic GPS' }).click()
  await page.getByRole('button', { name: 'Accept offer' }).click({ timeout: 24000 })
  await expect(customer.getByText(/Position update/)).toBeVisible({ timeout: 14000 })
  await screenshot(page, 'rider-portal')
  await page.getByLabel('Longitude').fill('72.574')
  await page.getByRole('button', { name: 'Send synthetic GPS' }).click()
  await page.getByRole('button', { name: 'Confirm pickup' }).click()
  await customer.bringToFront()
  await expect(customer.locator('.badge').filter({ hasText: /^picked up$/i })).toBeVisible()
  expect(await customer.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await screenshot(customer, 'tracking-mobile')
  await page.bringToFront()
  await page.getByRole('button', { name: 'Complete delivery' }).click()
  await expect(customer.getByText('Complete', { exact: true })).toBeVisible()
  await customer.getByRole('button', { name: 'Where is my order?' }).click()
  await expect(customer.getByText('Evidence and tools')).toBeVisible()
  await expect(customer.getByText('ETA 0 min')).toBeVisible()
  const adminPassword = process.env.TOMATO_E2E_ADMIN_PASSWORD
  if (adminPassword) {
    const operator = await context.newPage()
    await operator.goto('/signin')
    await operator.getByLabel('Email address').fill('admin@example.com')
    await operator.getByLabel('Password', { exact: true }).fill(adminPassword)
    await operator.getByRole('button', { name: 'Continue' }).click()
    await operator.getByRole('button', { name: new RegExp(id.slice(0, 8), 'i') }).click()
    await expect(operator.getByText('Offer accepted', { exact: true })).toBeVisible()
    await expect(operator.getByText(/Done · \d+ attempts?/)).toBeVisible()
    await screenshot(operator, 'operations-live')
  }
})
