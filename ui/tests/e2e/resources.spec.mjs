import assert from 'node:assert/strict'

// Going back to the repositories shows what is already known, without waiting for the API.
export default async function(page, { base, scenario }) {
  await scenario('deployment')
  // Delayed client API calls make accidental navigation round trips observable.
  await page.route('**/api/**', async route => {
    if (route.request().method() === 'GET' && !route.request().url().includes('_nuxt_icon')) await new Promise(r => setTimeout(r, 750))
    await route.continue()
  })
  await page.goto(base + '/')
  await page.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
  await page.locator('main a[href="/settings/repositories/1"]').first().click()
  await page.waitForURL(base + '/settings/repositories/1')
  await page.locator('#automation-heading').waitFor()
  const elapsed = await page.evaluate(async () => {
    const started = performance.now()
    const done = new Promise(resolve => {
      const observer = new MutationObserver(() => {
        if (document.querySelector('#repos-title')) { observer.disconnect(); requestAnimationFrame(() => resolve(performance.now() - started)) }
      })
      observer.observe(document.body, { childList: true, subtree: true })
    })
    document.querySelector('main a[href="/settings/repositories"]').click()
    return done
  })
  assert.ok(elapsed < 400, `the known list paints without waiting for the 750ms API delay (${elapsed.toFixed(1)}ms)`)
}
