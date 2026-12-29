import assert from 'node:assert/strict'

const live = page => page.waitForFunction(() => document.querySelector('#__nuxt')?.__vue_app__?.config.globalProperties.$nuxt?.isHydrating === false)
const order = page => page.locator('[data-place] h2').allTextContents()

// The board in a real browser: five places, no page scroll sideways, no
// hydration trouble in either theme, and an answer that moves the frame.
export default async function (page, { base, scenario, requests }) {
  const problems = []
  page.on('console', message => { if (['error', 'warning'].includes(message.type())) problems.push(message.text()) })
  page.on('pageerror', error => problems.push(String(error)))

  for (const [width, colorScheme] of [[320, 'light'], [390, 'dark'], [1440, 'light']]) {
    await page.setViewportSize({ width, height: 900 })
    await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' })
    await page.goto(base + '/')
    await live(page)
    await page.locator('[data-place]').nth(4).waitFor()
    assert.equal(await page.title(), 'Board · Forge')
    assert.equal((await order(page))[0], width < 1024 ? 'Waiting for you' : 'Planned')
    assert.equal((await order(page)).length, 5)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `sideways scroll at ${width}`)
    const small = await page.locator('[data-place]').evaluateAll(places => places.flatMap(place => [...place.querySelectorAll('a,button,summary')])
      .filter(control => control.getBoundingClientRect().height < 44).map(control => control.textContent))
    assert.deepEqual(small, [], 'every control is at least 44px high')
    // Where GitHub runs no tests the closed frame says so, on one line.
    const untested = page.locator('[data-untested]').first()
    assert.equal(await untested.innerText(), 'no tests on GitHub')
    assert.ok((await untested.boundingBox()).height < 24, `the note about tests wraps at ${width}`)
    // The longest question Forge may ask is drawn whole, outside Details.
    const whole = await page.locator('[data-question]').evaluate(element => {
      const asked = element.textContent
      element.textContent = 'Longword '.repeat(18).slice(0, 159) + '?'
      const style = getComputedStyle(element), rect = element.getBoundingClientRect(), frame = element.closest('[data-work]').getBoundingClientRect()
      const fits = element.scrollHeight <= element.clientHeight + 1 && element.scrollWidth <= element.clientWidth
        && rect.right <= frame.right && style.textOverflow !== 'ellipsis' && style.webkitLineClamp === 'none' && !element.closest('details')
      element.textContent = asked
      return fits
    })
    assert.equal(whole, true, `the whole question shows at ${width}`)
    if (process.env.FORGE_E2E_SHOTS) await page.screenshot({ path: `${process.env.FORGE_E2E_SHOTS}/board-${width}-${colorScheme}.png`, fullPage: true })
    // The answers are in a dialog that fits the screen, and closing it answers nothing.
    await page.locator('[data-open-answers]').dblclick()
    await page.locator('[data-answer="drop"]').waitFor()
    await page.locator('[role="dialog"]').evaluate(dialog => Promise.all(dialog.getAnimations().map(animation => animation.finished)))
    const box = await page.locator('[role="dialog"]').boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 900, `the dialog fits at ${width}`)
    if (process.env.FORGE_E2E_SHOTS) await page.screenshot({ path: `${process.env.FORGE_E2E_SHOTS}/answer-${width}-${colorScheme}.png` })
    await page.locator('[data-dialog-footer] button').click()
    await page.locator('[role="dialog"]').waitFor({ state: 'detached' })
    assert.equal((await requests()).filter(request => request.path.endsWith('/answer')).length, 0)
  }

  // With motion allowed the frame glides, and the keyboard stays with it.
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto(base + '/')
  await live(page)
  await page.evaluate(() => {
    window.glides = []
    const animate = Element.prototype.animate
    Element.prototype.animate = function (...input) { window.glides.push(this.dataset.work); return animate.apply(this, input) }
  })
  const before = (await requests()).length
  await page.locator('[data-open-answers]').press('Enter')
  await page.waitForFunction(() => document.activeElement?.hasAttribute('data-dialog-question'))
  await page.waitForTimeout(450) // The second half of a double click is no answer.
  await page.locator('[data-answer="new"]').focus()
  await page.keyboard.press('Enter')
  await page.locator('[data-place="building"] [data-work="w-4"]').waitFor()
  const sent = (await requests()).slice(before).filter(request => request.method === 'POST')
  assert.deepEqual(sent.map(request => [request.path, request.body]), [['/api/works/w-4/answer', { ask_id: 'ask-1', answer_id: 'new' }]])
  assert.deepEqual(await page.evaluate(() => window.glides), ['w-4'])
  assert.equal(await page.evaluate(() => document.activeElement.closest('[data-work]')?.dataset.work), 'w-4')
  await scenario('default')

  assert.deepEqual(problems, [])
}
