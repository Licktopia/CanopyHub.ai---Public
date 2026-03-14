/**
 * Amplify configuration for the landing page.
 *
 * This is the primary login surface — unlike the other frontends which redirect
 * here, this app handles the actual Cognito sign-in/sign-up/forgot-password flows.
 */
import { Amplify } from 'aws-amplify'

const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID ?? ''
const userPoolClientId = import.meta.env.VITE_COGNITO_APP_CLIENT_ID ?? ''

export const COGNITO_ENABLED = !!(userPoolId && userPoolClientId)

/** Where to redirect after successful login. */
export const SIPSQUIRREL_URL = import.meta.env.VITE_SIPSQUIRREL_URL ?? 'https://sipsquirrel.canopyhub.ai'

export function configureCognito(): void {
  if (!COGNITO_ENABLED) return

  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
      },
    },
  })
}
