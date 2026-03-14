/**
 * Root component — hash-based router for the landing/auth pages.
 *
 * Routes:
 *   #/                -> Marketing landing page
 *   #/login           -> Email + password sign-in
 *   #/signup          -> Account creation
 *   #/verify          -> Email verification code
 *   #/forgot-password -> Password reset flow
 */
import { useHashRoute } from '@/hooks/useHashRoute'
import { LandingPage } from '@/pages/LandingPage'
import { LoginPage } from '@/pages/LoginPage'
import { SignupPage } from '@/pages/SignupPage'
import { VerifyPage } from '@/pages/VerifyPage'
import { ForgotPasswordPage } from '@/pages/ForgotPasswordPage'
import { ChangePasswordPage } from '@/pages/ChangePasswordPage'
import { LogoutPage } from '@/pages/LogoutPage'

export default function App() {
  const { route, navigate } = useHashRoute()

  switch (route) {
    case '/login':
      return <LoginPage navigate={navigate} />
    case '/signup':
      return <SignupPage navigate={navigate} />
    case '/verify':
      return <VerifyPage navigate={navigate} />
    case '/forgot-password':
      return <ForgotPasswordPage navigate={navigate} />
    case '/change-password':
      return <ChangePasswordPage navigate={navigate} />
    case '/logout':
      return <LogoutPage navigate={navigate} />
    default:
      return <LandingPage navigate={navigate} />
  }
}
