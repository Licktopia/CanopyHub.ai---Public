/**
 * Minimal hash-based router — avoids adding react-router for 5 pages.
 *
 * Routes: #/ (landing), #/login, #/signup, #/verify, #/forgot-password
 */
import { useState, useEffect, useCallback } from 'react'

export type Route = '/' | '/login' | '/signup' | '/verify' | '/forgot-password' | '/change-password' | '/logout'

function getRoute(): Route {
  const hash = window.location.hash.slice(1) || '/'
  const valid: Route[] = ['/', '/login', '/signup', '/verify', '/forgot-password', '/change-password', '/logout']
  return valid.includes(hash as Route) ? (hash as Route) : '/'
}

export function useHashRoute() {
  const [route, setRoute] = useState<Route>(getRoute)

  useEffect(() => {
    const handler = () => setRoute(getRoute())
    window.addEventListener('hashchange', handler)
    return () => window.removeEventListener('hashchange', handler)
  }, [])

  const navigate = useCallback((to: Route) => {
    window.location.hash = to
  }, [])

  return { route, navigate }
}
