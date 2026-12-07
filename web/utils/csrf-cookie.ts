export const getCsrfCookieName = (apiPrefix: string, cookieDomain: string, pageOrigin?: string) => {
  if (cookieDomain.trim())
    return 'csrf_token'

  const protocol = new URL(apiPrefix, pageOrigin ?? 'http://localhost').protocol
  return protocol === 'https:' ? '__Host-csrf_token' : 'csrf_token'
}
