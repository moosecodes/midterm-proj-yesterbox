// Why a sign-in stopped. The server redirects back here with `?auth_error=<code>`;
// only these fixed codes are understood and nothing from the URL is ever shown.
const AUTH_ERROR_TEXT: Record<string, string> = {
  cancelled: 'Sign-in was cancelled. Choose "Continue with Google" to try again.',
  expired: 'That sign-in link expired or was already used. Please start again.',
  gmail_permissions:
    'Yesterbox needs permission to read your Gmail and save drafts. Sign in again and leave the Gmail permissions ticked. The Calendar permission is optional.',
  google_unreachable: 'Google could not be reached. Please try signing in again.',
  no_refresh_token:
    'Google did not give Yesterbox a lasting connection. Remove Yesterbox at myaccount.google.com/permissions, then sign in again.',
  failed: 'Google sign-in could not be completed. Please try again.',
  server_error: 'Yesterbox could not finish signing you in. Please try again in a few minutes.',
}

export const GENERIC_AUTH_ERROR = 'Sign-in could not be completed. Please try again.'

export const CONNECTION_ERROR =
  "Can't reach Yesterbox right now. Check your connection and try again."

/** The message for `?auth_error=...` in a query string, or null when there is none. */
export function authErrorMessage(search: string): string | null {
  const code = new URLSearchParams(search).get('auth_error')
  if (code === null) return null
  return Object.hasOwn(AUTH_ERROR_TEXT, code) ? AUTH_ERROR_TEXT[code] : GENERIC_AUTH_ERROR
}

/** The address with `auth_error` removed, so a reload does not show the message again. */
export function withoutAuthError(href: string): string {
  const url = new URL(href)
  url.searchParams.delete('auth_error')
  return `${url.pathname}${url.search}${url.hash}`
}
