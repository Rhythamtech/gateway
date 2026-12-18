import * as React from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ApiError, changePassword } from "@/lib/auth"
import { authRequestErrorMessage } from "@/lib/auth-errors"

export function ChangePasswordDialog({ email }: { email: string }) {
  const id = React.useId()
  const [open, setOpen] = React.useState(false)
  const [saving, setSaving] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [passwordsMismatch, setPasswordsMismatch] = React.useState(false)

  async function submit(event: React.SyntheticEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return

    const form = event.currentTarget
    const values = new FormData(form)
    const currentPassword = String(values.get("current-password") ?? "")
    const newPassword = String(values.get("new-password") ?? "")
    const confirmation = String(values.get("confirm-password") ?? "")
    const length = Array.from(newPassword).length
    if (length < 8 || length > 128) {
      setError("Use 8 to 128 characters for your new password.")
      return
    }

    setError(null)
    if (newPassword !== confirmation) {
      setPasswordsMismatch(true)
      return
    }

    setSaving(true)
    try {
      await changePassword(currentPassword, newPassword)
      form.reset()
      setOpen(false)
      toast.success("Password updated.")
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setError(
          "Your session has expired. Sign in again to change your password."
        )
      } else if (
        reason instanceof ApiError &&
        [400, 409, 422].includes(reason.status)
      ) {
        setError(reason.message)
      } else {
        setError(
          authRequestErrorMessage(
            reason,
            "Unable to update your password. Please try again."
          )
        )
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (saving) return
        setError(null)
        setPasswordsMismatch(false)
        setOpen(nextOpen)
      }}
    >
      <DialogTrigger asChild>
        <Button type="button" variant="outline" size="sm">
          Change password
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-sm overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Change password</DialogTitle>
          <DialogDescription>
            Use 8 to 128 characters for your new password.
          </DialogDescription>
        </DialogHeader>
        <form
          onSubmit={submit}
          onChange={() => {
            setError(null)
            setPasswordsMismatch(false)
          }}
        >
          <input
            type="hidden"
            name="username"
            autoComplete="username"
            value={email}
          />
          <fieldset disabled={saving} className="grid gap-4 p-5">
            <div className="grid gap-2">
              <Label htmlFor={`${id}-current`}>Current password</Label>
              <Input
                id={`${id}-current`}
                name="current-password"
                type="password"
                autoComplete="current-password"
                required
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor={`${id}-new`}>New password</Label>
              <Input
                id={`${id}-new`}
                name="new-password"
                type="password"
                autoComplete="new-password"
                required
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor={`${id}-confirm`}>Confirm new password</Label>
              <Input
                id={`${id}-confirm`}
                name="confirm-password"
                type="password"
                autoComplete="new-password"
                aria-invalid={passwordsMismatch}
                aria-describedby={
                  passwordsMismatch ? `${id}-mismatch` : undefined
                }
                required
              />
              {passwordsMismatch && (
                <p
                  id={`${id}-mismatch`}
                  role="alert"
                  className="text-sm text-destructive"
                >
                  The new passwords don’t match.
                </p>
              )}
            </div>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
          </fieldset>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline" disabled={saving}>
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" disabled={saving}>
              {saving ? "Updating…" : "Update password"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
