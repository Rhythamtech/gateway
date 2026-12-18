import { ApiError } from "./auth"

export const INVALID_EMAIL_MESSAGE =
  "Enter a valid email address, such as name@example.com."

export function isInvalidAuthEmail(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 422 &&
    error.invalidBodyFields.includes("email")
  )
}

export function authRequestErrorMessage(
  error: unknown,
  fallback: string
): string {
  if (error instanceof TypeError) {
    return "Couldn’t connect to the service. Check your connection and try again."
  }
  if (error instanceof ApiError && error.status >= 500) {
    return "The service is temporarily unavailable. Please try again in a few minutes."
  }
  return fallback
}

export function signInErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 401) {
    return "Invalid email or password."
  }
  if (
    error instanceof ApiError &&
    error.status === 403 &&
    error.message === "User is inactive"
  ) {
    return "This account is inactive. Ask your Gateway administrator to reactivate it."
  }
  return authRequestErrorMessage(error, "Unable to sign in. Please try again.")
}
