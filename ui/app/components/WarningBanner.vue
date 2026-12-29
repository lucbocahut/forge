<script setup lang="ts">
import type { Warning } from '~/utils/runtime'

defineProps<{ warning: Warning }>()
</script>

<template>
  <UAlert
    role="status"
    color="warning"
    variant="subtle"
    :description="warning.text"
    :actions="warning.to ? [{ label: warning.label, to: warning.to, color: 'neutral', variant: 'outline' }] : []"
  />
</template>
