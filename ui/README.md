# Web app

What is left of the old Forge web app (Nuxt 4): sign-in, the list of repositories
and the settings of one repository, including what an Xcode project needs. The new
screens will be built here. Other old addresses lead to the repositories.

The browser talks only to the app's own server, which passes `/api/**` and the sign-in
addresses on to the Forge API named by `NITRO_FORGE_API` (`server/middleware/forge-proxy.ts`).

```sh
npm ci
npm run dev:sample   # with made-up data
npm run dev          # against a running Forge API
npm test             # unit tests, no browser or network
npm run typecheck
npm run test:e2e     # real browser, made-up data
```

`test:e2e` builds the app if `.output/` is missing, starts `tests/e2e/mock-api.mjs` and runs
every `tests/e2e/*.spec.mjs`. Each spec exports `default async (page, { base, scenario, requests })`:
`scenario(name)` switches the made-up data to `tests/e2e/fixtures/<name>/`, with `default/` for
what is missing there, and `requests()` lists what the app sent. The path `/api/repositories/enable`
reads `repositories-enable.json`, and an action answers with `repositories-enable.post.json`.
The scenario `down` makes the API unreachable.

| Variable | Meaning |
| --- | --- |
| `FORGE_BROWSER_PATH` | Browser to use. Without it, run `npx playwright-core install chromium` once |
| `FORGE_PLAYWRIGHT_MODULE` | Another copy of `playwright-core` |
| `FORGE_CHROMIUM_SANDBOX` | `0` starts the browser without its sandbox, where that cannot work |
| `FORGE_E2E_SPEC` | Only these spec files, separated by commas |
