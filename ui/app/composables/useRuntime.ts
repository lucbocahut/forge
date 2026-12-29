import type { RuntimeView } from '~/utils/runtime'

export function useRuntime() {
  const api = useForgeApi()
  return useResource<RuntimeView>('/api/runtime', path => api.get<RuntimeView>(path))
}
