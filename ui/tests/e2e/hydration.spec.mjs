import assert from 'node:assert/strict'

export default async function(page, { base, scenario }) {
  // Exercise a browser locale/timezone different from the server's defaults.
  const context = await page.context().browser().newContext({ locale: 'fr-FR', timezoneId: 'Pacific/Honolulu' })
  try {
    for (const path of ['/settings/repositories/2']) {
      const view = await context.newPage()
      const errors = []
      view.on('console', message => { if (/hydration/i.test(message.text())) errors.push(message.text()) })
      view.on('pageerror', error => errors.push(error.message))
      await view.goto(base + path)
      await view.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
      assert.deepEqual(errors, [], `${path} hydrates without timezone or locale mismatches`)
      await view.locator('summary').filter({ hasText: 'More settings' }).click()
      await view.locator('summary').filter({ hasText: 'Diagnostics' }).click()
      const text = await view.locator('#repo-checked-at').textContent()
      assert.ok(text.startsWith('Last checked '))
      assert.ok(!/\d{4}-\d{2}-\d{2}T/.test(text), 'mounted dates use the browser locale')
      await view.close()
    }
  } finally { await context.close() }

  // Server-rendered controls must not accept edits or submit native forms
  // before Vue installs their handlers (also covers unavailable JavaScript).
  const pending = await page.context().browser().newContext({ javaScriptEnabled: false })
  try {
    const view = await pending.newPage()
    await scenario('repository-settings')
    await view.goto(base + '/settings/repositories/2')
    assert.equal(await view.getByLabel('Merging', { exact: true }).isDisabled(), true)
  } finally { await pending.close() }
}
