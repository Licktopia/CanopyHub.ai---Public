/**
 * Amplify configuration for Cognito authentication.
 *
 * Reads User Pool settings from Vite environment variables:
 *   VITE_COGNITO_USER_POOL_ID   — e.g. "us-east-1_yZs08pl7h"
 *   VITE_COGNITO_APP_CLIENT_ID  — the sipsquirrel app client ID
 *   VITE_LANDING_URL            — canopyhub.ai landing page (login/signup)
 *
 * Call configureCognito() once at app startup (main.tsx) before any auth calls.
 */
import { Amplify } from '@aws-amplify/core'

const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID ?? ''
const userPoolClientId = import.meta.env.VITE_COGNITO_APP_CLIENT_ID ?? ''
// Region is embedded in the userPoolId (e.g. "us-east-1_abc123") — Amplify extracts it automatically.

/** URL of the landing page — unauthenticated users are redirected here. */
export const LANDING_URL = import.meta.env.VITE_LANDING_URL ?? 'https://canopyhub.ai'

export function configureCognito(): void {
  if (!userPoolId || !userPoolClientId) {
    console.warn('Cognito env vars not set — auth will not work')
    return
  }

  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
        loginWith: {
          email: true,
        },
      },
    },
  })
}
