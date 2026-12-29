export default defineNuxtConfig({
  compatibilityDate: '2026-09-01',
  modules: ['@nuxt/ui'],
  css: ['~/assets/css/main.css'],
  ssr: true,
  devtools: { enabled: false },
  // The repository pages are what is left of the old screens. Addresses of the
  // others, which GitHub checks and older notices may still name, lead there.
  routeRules: Object.fromEntries([
    '/', '/factory', '/installation', '/onboarding', '/reset', '/setup-help', '/issues/**', '/planning/**', '/pull-requests/**',
    '/settings', '/settings/agents', '/settings/connections', '/settings/github', '/settings/harnesses',
  ].map(path => [path, { redirect: { to: '/settings/repositories', statusCode: 302 as const } }])),
  runtimeConfig: {
    forgeApi: 'http://127.0.0.1:8788',   // NITRO_FORGE_API overrides
    forgeUpstreamSecretFile: '',         // NITRO_FORGE_UPSTREAM_SECRET_FILE: proves requests come through this UI
    public: { pollInterval: 5000, forgeSetupPending: false },
  },
  app: {
    head: {
      titleTemplate: '%s · Forge',
      htmlAttrs: { lang: 'en' },
      link: [{ rel: 'icon', type: 'image/svg+xml', href: '/favicon.svg' }],
    },
  },
  colorMode: { preference: 'system', fallback: 'dark', classSuffix: '' },
  // Nuxt UI draws its own `i-lucide-*` icons (loading spinners, the
  // USelectMenu chevron and check). @nuxt/icon serves those from
  // /api/_nuxt_icon/**, and under the default `serverBundle: 'auto'` it
  // fetches them from the Iconify API at runtime — which a Forge server has
  // no route to. `local` compiles @iconify-json/lucide into the Nitro
  // bundle, so the icons come off disk and nothing leaves the box.
  icon: { serverBundle: 'local' },
  nitro: { compressPublicAssets: false },
})
