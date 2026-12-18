import * as React from "react"

import {
  ApiError,
  cacheUser,
  clearAuthTokens,
  getCachedUser,
  getCurrentUser,
  type CurrentUser,
} from "@/lib/auth"
import { authRequestErrorMessage } from "@/lib/auth-errors"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"

type AuthGateProps = {
  children: (user: CurrentUser) => React.ReactNode
  requiresSuperuser?: boolean
  validationKey?: string
  loadingFallback?: React.ReactNode
}

export function AuthGate({
  children,
  requiresSuperuser = false,
  validationKey,
  loadingFallback,
}: AuthGateProps) {
  const [user, setUser] = React.useState<CurrentUser | null>(getCachedUser)
  const [error, setError] = React.useState<string | null>(null)
  const [retryCount, setRetryCount] = React.useState(0)

  React.useEffect(() => {
    let cancelled = false

    getCurrentUser()
      .then((currentUser) => {
        if (cancelled) return
        setUser(currentUser)
        cacheUser(currentUser)
      })
      .catch((requestError: unknown) => {
        if (cancelled) return

        if (requestError instanceof ApiError && requestError.status === 401) {
          clearAuthTokens()
          const next = `${window.location.pathname}${window.location.search}`
          window.location.replace(`/login?next=${encodeURIComponent(next)}`)
          return
        }

        if (getCachedUser()) return

        setError(
          authRequestErrorMessage(
            requestError,
            "Unable to verify your session. Please try again."
          )
        )
      })

    return () => {
      cancelled = true
    }
  }, [retryCount, validationKey])

  if (!user && !error) {
    if (loadingFallback) return loadingFallback
    return (
      <main
        className="flex min-h-64 items-center justify-center p-6"
        role="status"
      >
        <p className="text-sm text-muted-foreground">Checking your session…</p>
      </main>
    )
  }

  if (error) {
    return (
      <main className="flex min-h-svh items-center justify-center p-6">
        <Card className="w-full max-w-md">
          <CardHeader>
            <CardTitle>
              <h1>Unable to load your account</h1>
            </CardTitle>
            <CardDescription>{error}</CardDescription>
          </CardHeader>
          <CardContent>
            <Button
              onClick={() => {
                setError(null)
                setUser(null)
                setRetryCount((count) => count + 1)
              }}
            >
              Try again
            </Button>
          </CardContent>
        </Card>
      </main>
    )
  }

  if (requiresSuperuser && user?.role !== "superuser") {
    return (
      <main className="flex min-h-svh items-center justify-center p-6">
        <Card className="w-full max-w-md">
          <CardHeader>
            <CardTitle>
              <h1>Access denied</h1>
            </CardTitle>
            <CardDescription>
              This page is available to superusers only.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Button asChild>
              <a href="/dashboard">Back to dashboard</a>
            </Button>
          </CardContent>
        </Card>
      </main>
    )
  }

  return user ? children(user) : null
}
