/**
 * After successful sign-in, redirect to the target app with Cognito tokens
 * in the URL hash fragment. This bridges the cross-origin localStorage gap
 * in local development (different ports = different origins).
 *
 * In production (same domain), this is still harmless — the receiving app
 * stores tokens and cleans the URL.
 */
import { fetchAuthSession } from 'aws-amplify/auth'

export async function redirectWithTokens(targetUrl: string): Promise<void> {
  try {
    const session = await fetchAuthSession()
    const accessToken = session.tokens?.accessToken?.toString()
    const idToken = session.tokens?.idToken?.toString()

    if (accessToken && idToken) {
      const params = new URLSearchParams({
        access_token: accessToken,
        id_token: idToken,
      })
      window.location.href = `${targetUrl}#${params.toString()}`
      return
    }
  } catch {
    // Session fetch failed — fall through to plain redirect
  }

  window.location.href = targetUrl
}
