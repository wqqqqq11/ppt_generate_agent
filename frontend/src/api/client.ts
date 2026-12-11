export class ApiError extends Error {
  constructor(public code: string, message: string, public status: number, public details: unknown = {}) { super(message) }
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  let response: Response
  try { response = await fetch(`/api${path}`, { ...options, headers, credentials: 'omit' }) }
  catch { throw new ApiError('network_error', '连接中断。当前输入已保留，请检查网络后重试。', 0) }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(body.code || 'request_failed', body.message || `请求失败（${response.status}）`, response.status, body.details)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}
export const post = <T>(path: string, body: unknown) => api<T>(path, { method: 'POST', body: JSON.stringify(body) })
export function message(error: unknown) { return error instanceof Error ? error.message : '操作未完成，请重试' }
