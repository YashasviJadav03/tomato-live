export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public retryAfter: number | null = null) {
    super(message)
    this.name = 'ApiError'
  }
}

export async function toApiError(response: Response) {
  const body = await response.json().catch(() => null)
  const retry = response.headers.get('Retry-After')
  const delay = retry && /^\d+$/.test(retry) ? Number(retry) : null
  const code = body?.error?.code ?? 'REQUEST_FAILED'
  const messages: Record<string, string> = {
    OFFER_EXPIRED: 'This offer expired. Refresh your offers to see what is available.',
    RIDER_INELIGIBLE: 'This rider is no longer eligible. Check freshness and capacity.',
    PAYMENT_REQUIRED: 'Payment must succeed before the restaurant can accept this order.',
    INVALID_ORDER_TRANSITION: 'The order has changed. Refresh and check the current status.',
  }
  const message = response.status === 429
    ? 'Request limit reached. Try again' + (delay === null ? ' shortly.' : ' in ' + delay + ' seconds.')
    : code === 'INVALID_CREDENTIALS' ? 'Email or password is incorrect.'
      : response.status === 401 ? 'Your session could not be verified. Sign in again.'
      : response.status === 403 ? 'Your role does not have access.'
        : response.status === 404 ? 'This resource is unavailable to this account.'
          : messages[code] ?? (response.status >= 500 ? 'The service is temporarily unavailable.' : body?.error?.message ?? 'The request failed.')
  return new ApiError(response.status, code, message, delay)
}

export async function api<T>(path: string, options: { token?: string; body?: unknown; signal?: AbortSignal; headers?: Record<string, string> } = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.token) headers.set('Authorization', 'Bearer ' + options.token)
  if (options.body !== undefined) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(path, { method: options.body === undefined ? 'GET' : 'POST', headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body), signal: options.signal, cache: 'no-store' })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new ApiError(0, 'NETWORK_ERROR', 'Could not reach Tomato Live. Check your connection.')
  }
  if (!response.ok) throw await toApiError(response)
  return response.json() as Promise<T>
}

export function message(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong.'
}
