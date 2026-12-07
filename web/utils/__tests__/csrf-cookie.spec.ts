import { getCsrfCookieName } from '../csrf-cookie'

// Relative API URLs must follow the page scheme to match the backend's cookies.
describe('getCsrfCookieName', () => {
  it.each([
    ['/console/api', '', 'https://dify.example.com', '__Host-csrf_token'],
    ['/console/api', '', 'http://localhost:3000', 'csrf_token'],
    ['https://api.example.com/console/api', '', 'http://localhost', '__Host-csrf_token'],
    ['http://api.example.com/console/api', '', 'https://dify.example.com', 'csrf_token'],
    ['/console/api', '1', 'https://dify.example.com', 'csrf_token'],
    ['/console/api', '  ', 'https://dify.example.com', '__Host-csrf_token'],
    ['/console/api', '', undefined, 'csrf_token'],
  ])('should select the correct cookie for %s, domain %s and origin %s', (prefix, domain, origin, expected) => {
    expect(getCsrfCookieName(prefix, domain, origin)).toBe(expected)
  })
})
