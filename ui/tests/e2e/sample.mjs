// `npm run dev:sample`: the development server on the made-up data of
// tests/e2e/fixtures, without a Forge. The sample lives only here: neither the
// built UI nor the status API holds it or has a switch for it.
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const ui = fileURLToPath(new URL('../..', import.meta.url))
const port = process.env.FORGE_MOCK_PORT || '8788'
const children = [
  spawn(process.execPath, ['tests/e2e/mock-api.mjs'], { cwd: ui, stdio: 'inherit', env: { ...process.env, FORGE_MOCK_PORT: port } }),
  spawn('npx', ['nuxt', 'dev'], { cwd: ui, stdio: 'inherit', env: { ...process.env, NITRO_FORGE_API: `http://127.0.0.1:${port}` } }),
]
const stop = () => children.forEach(child => child.kill())
process.on('SIGINT', stop).on('SIGTERM', stop)
children.forEach(child => child.on('exit', stop))
