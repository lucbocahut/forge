<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
const { name, named } = useFactoryIdentity()
const { session, logout } = useOperator()
const logoutError = ref('')
async function signOut() {
  logoutError.value = ''
  try { await logout() } catch { logoutError.value = 'Sign-out failed. Try again.' }
}
const accountItems = computed<DropdownMenuItem[][]>(() => [
  [{ label: session.value?.operator?.login, type: 'label' }],
  [{ label: 'Sign out', icon: 'i-lucide-log-out', onSelect: signOut }],
])
</script>
<template>
  <header class="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-x-5 gap-y-2 px-4 py-3 sm:px-7 sm:py-4">
    <NuxtLink to="/" :aria-label="named ? `Forge · ${name} home` : 'Forge home'" class="flex min-w-0 max-w-full items-center gap-2.5 text-lg font-bold tracking-tight text-white no-underline">
      <span aria-hidden="true" class="grid size-7 shrink-0 -rotate-6 place-items-center rounded-md border border-mint-200 text-mint-200">F</span>
      <span class="min-w-0 break-words [overflow-wrap:anywhere]">
        Forge<span v-if="named" class="ml-2 text-xs font-normal text-muted">{{ name }}</span>
      </span>
    </NuxtLink>
    <div class="flex flex-wrap items-center gap-x-5 gap-y-2">
      <UDropdownMenu v-if="session?.operator" :items="accountItems" :content="{ align: 'end' }">
        <UButton
          icon="i-lucide-circle-user-round"
          color="neutral"
          variant="ghost"
          :aria-label="`Account menu for ${session.operator.login}`"
          title="Account"
        />
      </UDropdownMenu>
      <span v-if="logoutError" role="alert" class="text-sm">{{ logoutError }}</span>
    </div>
  </header>
</template>
