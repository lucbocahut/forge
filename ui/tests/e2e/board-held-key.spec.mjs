import assert from 'node:assert/strict'

// Enter is held down while a poll replaces the question: its dialog closes and nothing is
// answered, the new question's text has the keyboard, and a new press answers it.
export default async function (page, { base, requests, replaceQuestion }) {
  const answers = async () => (await requests()).filter(request => request.method === 'POST' && request.path.endsWith('/answer')).map(request => request.body)
  await page.goto(base + '/')
  await page.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
  await page.locator('[data-open-answers]').press('Enter')
  // Begin the press beside the answers, then rest on one, so that every key that follows is a repeat.
  await page.waitForFunction(() => document.activeElement?.hasAttribute('data-dialog-question'))
  await page.keyboard.down('Enter')
  await page.locator('[data-answer="new"]').focus()
  await page.keyboard.down('Enter')
  const old = await page.locator('[data-answer="new"]').elementHandle()
  await replaceQuestion('ask-2')
  const until = Date.now() + 15000
  while (await old.evaluate(element => element.isConnected)) {
    assert.ok(Date.now() < until, 'the poll brings the new question')
    await page.keyboard.down('Enter')
  }
  for (let press = 0; press < 5; press++) await page.keyboard.down('Enter')
  assert.equal(await page.evaluate(() => document.activeElement.hasAttribute('data-question')), true)
  await page.locator('[data-open-answers]').evaluate(button => button.click())
  await page.locator('[data-answer="new"]').focus()
  for (let press = 0; press < 5; press++) await page.keyboard.down('Enter')
  await page.locator('[data-answer="new"]').evaluate(button => button.click())
  assert.deepEqual(await answers(), [])
  await page.keyboard.up('Enter')
  await page.waitForTimeout(450)
  await page.locator('[data-answer="new"]').press('Enter')
  await page.locator('[data-place="building"] [data-work="w-4"]').waitFor()
  assert.deepEqual(await answers(), [{ ask_id: 'ask-2', answer_id: 'new' }])
}
