import assert from 'node:assert/strict'

export default async function (page, { base, scenario }) {
  await scenario('default')
  await page.goto(base + '/settings/repositories')
  await page.locator('main h1').waitFor()
  assert.equal(await page.locator('main').count(), 1, 'the layout owns the only main landmark')

  // Missing App access keeps setup visible and diagnostics available, without permitting refresh.
  await page.route('**/api/repositories?repo_id=2', async route => {
    const response = await route.fetch({ headers: { ...route.request().headers(), 'if-none-match': '' } })
    const body = await response.json()
    for (const repo of body.repositories ?? []) { repo.protection_status = 'access_needed'; repo.access_ready = false }
    await route.fulfill({response,json:body})
  })
  await page.goto(base + '/settings/repositories/2')
  await page.getByRole('button', { name: 'Continue setup', exact: true }).waitFor()
  await page.locator('summary').filter({ hasText: 'More settings' }).click()
  await page.locator('summary').filter({ hasText: 'Diagnostics' }).click()
  await page.waitForFunction(() => [...document.querySelectorAll('button')].some(button => button.textContent.trim() === 'Refresh repository' && button.disabled))
  await page.unroute('**/api/repositories?repo_id=2')
}
