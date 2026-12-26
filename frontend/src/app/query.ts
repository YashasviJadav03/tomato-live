import { QueryClient, useQuery } from '@tanstack/react-query'
import { api, ApiError } from '../lib/api'
import { useSession } from './session'

export const queryClient = new QueryClient({
  defaultOptions: { queries: {
    staleTime: 5000,
    retry: (count, error) => count < 1 && (!(error instanceof ApiError) || error.status === 0 || error.status >= 500),
    refetchOnWindowFocus: false,
  } },
})
export function useRead<T>(path: string, options: { enabled?: boolean; poll?: number; public?: boolean } = {}) {
  const { session } = useSession()
  return useQuery({
    queryKey: [options.public ? 'public' : session?.actor.id, path],
    enabled: options.enabled !== false && (options.public || Boolean(session)),
    queryFn: ({ signal }) => api<T>(path, { token: options.public ? undefined : session?.token, signal }),
    refetchInterval: (query) => {
      const error = query.state.error
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false
      return options.poll ?? false
    },
  })
}
