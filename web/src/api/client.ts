/** Authenticated, same-origin operator API. Tokens are kept in component memory. */
export async function operatorRequest<T = any>(
  token: string, path: string, body?: object, signal?: AbortSignal,
): Promise<T> {
  const response = await fetch('/api/v1/' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal,
    cache: 'no-store',
  })
  if (!response.ok) throw new Error('Request rejected: ' + response.status)
  return response.json() as Promise<T>
}
