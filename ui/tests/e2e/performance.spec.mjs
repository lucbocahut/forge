import assert from 'node:assert/strict'

// Every kept page carries its first view in the server's HTML.
export default async function(page, { base }) {
  for (const [path, marker] of [
    ['/', 'data-work="'], ['/settings', 'id="capacity-build"'], ['/settings/repositories', 'data-key="1"'],
    ['/settings/github', 'data-key="build"'],
  ]) {
    const response = await page.request.get(base + path)
    assert.equal(response.status(), 200)
    assert.ok((await response.text()).includes(marker), `${path} includes its first view in server HTML`)
  }
}
