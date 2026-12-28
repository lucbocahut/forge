import assert from 'node:assert/strict'

export default async function (page, { base, scenario, requests }) {
  await scenario('repository-settings')
  await page.goto(base + '/settings/repositories/2')
  const policy = page.locator('#merge-policy')
  await policy.waitFor()
  assert.match(await policy.innerText(), /Require human approval/)
  assert.equal(await page.getByRole('button', { name: 'Save merging', exact: true }).count(), 0)
  assert.equal((await requests()).filter(row => row.method === 'POST' && row.path.includes('policy')).length, 0)
}
