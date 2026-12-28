import assert from 'node:assert/strict'

export default async function (page, { base, scenario, requests }) {
  await scenario('auth-required')
  const response = await page.goto(base + '/settings')
  await page.waitForURL(base + '/login')
  assert.equal(await page.title(), 'Sign in · Forge')
  assert.equal(await page.getByRole('link', { name: 'Continue with GitHub' }).getAttribute('href'), '/auth/github/start')
  assert.ok(!(await response.text()).includes('controls_token'))
  let reads = await requests()
  assert.equal(reads.filter(r => r.path.startsWith('/api/') && r.path !== '/api/auth/session').length, 0,
    'signed-out SSR must not read private API data')
  assert.equal(await page.getByRole('navigation').count(), 0)

  // A heading and the one-line explanation, no notice.
  await page.getByRole('heading', { level: 1, name: 'Welcome back' }).waitFor()
  await page.getByText('Sign in with the GitHub account your Forge administrator authorized.').waitFor()
  assert.equal(await page.getByRole('alert').count(), 0)

  // Every failed callback lands on ?error=sign_in: no account named.
  await page.goto(base + '/login?error=sign_in')
  await page.getByRole('alert').filter({ hasText: 'That sign-in didn’t go through' }).waitFor()
  await page.getByRole('alert').filter({ hasText: 'ask your Forge administrator to add your account' }).waitFor()
  assert.equal(await page.getByRole('link', { name: 'Continue with GitHub' }).getAttribute('href'), '/auth/github/start')

  // Coming back from an agent connection keeps return_to on the same start URL.
  await page.goto(base + '/login?return_to=' + encodeURIComponent('/settings/agents?code=ABCD-EFGH'))
  await page.getByRole('status').filter({ hasText: 'Sign in to finish connecting your agent' }).waitFor()
  assert.equal(await page.getByRole('link', { name: 'Continue with GitHub' }).getAttribute('href'),
    '/auth/github/start?return_to=' + encodeURIComponent('/settings/agents?code=ABCD-EFGH'))

  // Before sign-in the page reads nothing but the session.
  await page.goto(base + '/login')
  await page.getByRole('link', { name: 'Continue with GitHub' }).waitFor()
  await page.waitForTimeout(600)
  reads = await requests()
  assert.deepEqual([...new Set(reads.filter(r => r.path.startsWith('/api/')).map(r => r.path))], ['/api/auth/session'],
    'the sign-in page must not call private APIs')

  // A phone: nothing wider than the screen.
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('link', { name: 'Continue with GitHub' }).waitFor()
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal scroll at 390px')
  await page.setViewportSize({ width: 1280, height: 800 })

  // While the browser leaves for GitHub the button says so. (The test keeps
  // the browser here by cancelling the navigation after the page handled the click.)
  await page.evaluate(() => window.addEventListener('click', e => e.preventDefault(), { once: true }))
  await page.getByRole('link', { name: 'Continue with GitHub' }).click()
  await page.getByRole('link', { name: 'Opening GitHub…' }).waitFor()
  assert.equal(await page.getByRole('link', { name: 'Opening GitHub…' }).getAttribute('aria-busy'), 'true')

  // A real click requests exactly the same OAuth start URL as before.
  await page.reload()
  let started = ''
  await page.route('**/auth/github/start**', route => { started = route.request().url(); return route.fulfill({ status: 200, contentType: 'text/html', body: 'GitHub' }) })
  await page.getByRole('link', { name: 'Continue with GitHub' }).click()
  await page.waitForURL(base + '/auth/github/start')
  assert.equal(started, base + '/auth/github/start')
  await page.unroute('**/auth/github/start**')

  // The sign-in service is down: a notice and a way to retry.
  await scenario('down')
  await page.goto(base + '/login')
  // Keep the service down until hydration installs the retry handler.
  await page.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
  await page.getByRole('alert').filter({ hasText: 'The sign-in desk is napping' }).waitFor()
  await page.getByRole('button', { name: 'Try again' }).waitFor()
  assert.equal(await page.getByRole('link', { name: 'Continue with GitHub' }).count(), 0)
  await scenario('auth-required')
  const retried = page.waitForResponse(response => response.url() === base + '/api/auth/session' && response.ok())
  await page.getByRole('button', { name: 'Try again' }).click()
  assert.equal((await (await retried).json()).operator, null)
  await page.getByRole('link', { name: 'Continue with GitHub' }).waitFor()

  await page.context().addCookies([{ name: 'synthetic_operator', value: 'yes', url: base }])
  await page.goto(base + '/')
  const account = page.getByRole('button', { name: 'Account menu for forge-operator' })
  await account.waitFor()
  assert.equal(await page.getByText('forge-operator', { exact: true }).count(), 0)
  await account.click()
  await page.getByRole('menu').getByText('forge-operator', { exact: true }).waitFor()
  await page.getByRole('menuitem', { name: 'Sign out' }).click()
  await page.waitForURL(base + '/login')
  assert.equal(await page.getByText('forge-operator', { exact: true }).count(), 0)
  reads = await requests()
  assert.equal(reads.filter(r => r.path === '/api/auth/logout' && r.method === 'POST').length, 1)

  // Expiry during an active page clears cached private responses and signs out.
  await page.context().addCookies([{ name: 'synthetic_operator', value: 'yes', url: base }])
  await page.goto(base + '/')
  await page.getByRole('button', { name: 'Account menu for forge-operator' }).waitFor()
  await page.context().clearCookies()
  await scenario('auth-expired')
  // Concurrent expired reads can replace an in-flight login navigation.
  await page.getByRole('link', { name: 'Continue with GitHub' }).waitFor({ timeout: 15000 })
  assert.equal(page.url(), base + '/login')
}
