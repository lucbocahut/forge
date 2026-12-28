import assert from 'node:assert/strict'

// Going back to the board shows what is already known, without waiting for the API.
export default async function(page, { base }) {
  // Delayed client API calls make accidental navigation round trips observable.
  await page.route('**/api/**', async route => {
    if (route.request().method() === 'GET' && !route.request().url().includes('_nuxt_icon')) await new Promise(r => setTimeout(r, 750))
    await route.continue()
  })
  await page.goto(base + '/')
  await page.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await page.waitForURL(base + '/settings')
  await page.locator('h1', { hasText: 'General' }).waitFor()
  const elapsed = await page.evaluate(async () => {
    const started = performance.now()
    const done = new Promise(resolve => {
      const observer = new MutationObserver(() => {
        if (document.querySelector('[data-work]')) { observer.disconnect(); requestAnimationFrame(() => resolve(performance.now() - started)) }
      })
      observer.observe(document.body, { childList: true, subtree: true })
    })
    document.querySelector('header a[href="/"]').click()
    return done
  })
  assert.ok(elapsed < 400, `a known board paints without waiting for the 750ms API delay (${elapsed.toFixed(1)}ms)`)
}
