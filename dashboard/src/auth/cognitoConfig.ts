import { Amplify } from '@aws-amplify/core'

const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID ?? ''
const userPoolClientId = import.meta.env.VITE_COGNITO_APP_CLIENT_ID ?? ''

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
        loginWith: { email: true },
      },
    },
  })
}
