import { useEffect, useState } from "react"
import { Activity, Plus, Ellipsis, RotateCw, Unplug, Users } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  completeProviderSignIn,
  completeProviderIdentity,
  isIdentityProvider,
  listProviderAccounts,
  disconnectProviderAccount,
  getProviderAccountUsage,
  listProviderLoginCapabilities,
  startProviderSignIn,
  type LoginProviderKind,
  type ProviderAccount,
  type ProviderAccountMatrix,
  type ProviderQuota,
  type ProviderSignIn,
} from "@/lib/auth"
import { parseApiTimestamp } from "@/lib/datetime"

const statusLabel: Record<ProviderAccount["status"], string> = {
  connected: "Connected",
  reconnect_required: "Reconnect required",
  disconnected: "Disconnected",
  rate_limit: "Rate limited",
  quota: "Quota exhausted",
}

const oauthExperience = {
  codex_login: {
    name: "Codex",
    issuer: "OpenAI",
    summary: "Connect a ChatGPT plan to route Codex requests through this provider.",
    usage: "Codex session and weekly limits with gateway usage over the past seven days.",
    connect: "Connect Codex account",
    signInTitle: "Connect your Codex account",
    signInDescription: "Sign in with the OpenAI account that has your ChatGPT plan. After authorization, copy the full address from the callback page and return here.",
  },
  antigravity_login: {
    name: "Antigravity",
    issuer: "Google",
    summary: "Connect a Google account to use its Antigravity model access.",
    usage: "Gemini weekly and 5-hour limits with gateway usage over the past seven days.",
    connect: "Connect Google account",
    signInTitle: "Connect your Google account",
    signInDescription: "Choose the Google account you use with Antigravity. After authorization, copy the full address from the callback page and return here.",
  },
} as const

function displayDate(value: string | null) {
  return parseApiTimestamp(value)?.toLocaleString() ?? "Unavailable"
}

function displayNumber(value: number | null) {
  return value?.toLocaleString() ?? "Unavailable"
}

function formatResetCountdown(value: string | null) {
  const reset = value ? parseApiTimestamp(value) : null
  if (!reset) return null
  const minutes = Math.ceil((reset.getTime() - Date.now()) / 60_000)
  if (minutes <= 0) return "Reset due"
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ${minutes % 60}m`
  return `${Math.floor(hours / 24)}d ${hours % 24}h ${minutes % 60}m`
}

function useCountdownClock() {
  const [, tick] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => tick((value) => value + 1), 60_000)
    return () => window.clearInterval(timer)
  }, [])
}

function isPreferredQuota(window: ProviderQuota, kind: LoginProviderKind) {
  if (kind === "codex_login") {
    return /(weekly|session)/i.test(window.name)
  }
  return kind === "antigravity_login" &&
    /gemini/i.test(window.name) &&
    !/argon/i.test(window.name) &&
    /(weekly|5\s*h|five.hour)/i.test(window.name)
}

function QuotaWindows({ windows, kind }: { windows: ProviderQuota[] | null; kind: LoginProviderKind }) {
  useCountdownClock()
  const preferredWindows = windows?.filter((window) => isPreferredQuota(window, kind)) ?? []

  if (!preferredWindows.length)
    return <span className="text-muted-foreground">Unavailable</span>

  return (
    <div className="flex min-w-0 flex-col divide-y">
      {preferredWindows.map((window, index) => {
        const percent = window.limit && window.remaining !== null
          ? Math.min(100, Math.max(0, (window.remaining / window.limit) * 100))
          : null
        const label = /weekly/i.test(window.name)
          ? "Weekly"
          : "5 hours"
        const used = window.limit !== null && window.remaining !== null
          ? Math.max(0, window.limit - window.remaining)
          : null
        const remainingTone = percent === null
          ? "text-muted-foreground"
          : percent > 70
            ? "text-emerald-500"
            : percent >= 30
              ? "text-amber-500"
              : "text-destructive"

        return (
          <div key={`${window.name}-${index}`} className="grid min-w-0 grid-cols-[minmax(5.5rem,0.8fr)_minmax(5rem,1.5fr)_minmax(5.5rem,auto)] items-center gap-2 py-3 first:pt-1 last:pb-1 sm:gap-3">
            <div className="flex min-w-0 items-center gap-2">
              <span aria-hidden="true" className={`size-2.5 shrink-0 rounded-full ${percent === null ? "bg-muted-foreground" : percent > 70 ? "bg-emerald-500" : percent >= 30 ? "bg-amber-500" : "bg-destructive"}`} />
              <span className="truncate text-xs font-medium sm:text-sm">{label}</span>
            </div>
            <div className="flex min-w-0 flex-col gap-1">
              {percent !== null ? (
                <div role="meter" aria-label={`${oauthExperience[kind === "codex_login" ? "codex_login" : "antigravity_login"].name} ${label} quota remaining`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} className="h-1.5 overflow-hidden rounded-full bg-muted">
                  <div className={`h-full rounded-full ${percent > 70 ? "bg-emerald-500" : percent >= 30 ? "bg-amber-500" : "bg-destructive"}`} style={{ width: `${percent}%` }} />
                </div>
              ) : <div className="h-1.5 rounded-full bg-muted" />}
              <div className="flex items-center justify-between gap-2 text-xs tabular-nums">
                <span className="truncate text-muted-foreground">{used === null ? "Usage unavailable" : `${displayNumber(used)} / ${displayNumber(window.limit)}${window.unit ? ` ${window.unit}` : ""}`}</span>
                <span className={`shrink-0 font-medium ${remainingTone}`}>{percent === null ? "—" : `${Math.round(percent)}%`}</span>
              </div>
            </div>
            <div className="min-w-0 text-right">
              {window.reset_at ? (
                <>
                  <div className="whitespace-nowrap text-xs font-medium tabular-nums sm:text-sm">in {formatResetCountdown(window.reset_at)}</div>
                  <div className="whitespace-nowrap text-[10px] text-muted-foreground">{displayDate(window.reset_at)}</div>
                </>
              ) : <span className="text-xs italic text-muted-foreground">No reset time</span>}
            </div>
          </div>
        )
      })}
    </div>
  )
}

export function ProviderAccountMatrixPanel({
  providerId,
  kind,
}: {
  providerId: string
  kind: LoginProviderKind
}) {
  const identity = isIdentityProvider(kind)
  const oauth = kind === "codex_login" || kind === "antigravity_login"
    ? oauthExperience[kind]
    : null
  const [matrix, setMatrix] = useState<{
    since: string | null
    accounts: (ProviderAccount | ProviderAccountMatrix["accounts"][number])[]
  } | null>(null)
  const [revision, setRevision] = useState(0)
  const [available, setAvailable] = useState(false)
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState(false)
  const [loadError, setLoadError] = useState("")
  const [actionError, setActionError] = useState("")
  const [signIn, setSignIn] = useState<ProviderSignIn | null>(null)
  const [callback, setCallback] = useState("")
  const [disconnect, setDisconnect] = useState<ProviderAccount | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([
      identity
        ? listProviderAccounts(providerId, controller.signal).then(
            (accounts) => ({ since: null, accounts })
          )
        : getProviderAccountUsage(providerId, controller.signal),
      listProviderLoginCapabilities(controller.signal),
    ])
      .then(([usage, capabilities]) => {
        if (controller.signal.aborted) return
        setMatrix(usage)
        setAvailable(
          capabilities.some((item) => item.kind === kind && item.available)
        )
        setLoadError("")
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setLoadError(
            error instanceof Error ? error.message : "Unable to load accounts."
          )
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [providerId, kind, identity, revision])

  useEffect(() => {
    if (!identity) return
    const url = new URL(window.location.href)
    const flow = new URLSearchParams(url.hash.slice(1)).get("identity-flow")
    if (!flow) return
    url.hash = ""
    window.history.replaceState(window.history.state, "", url)
    void completeProviderIdentity(providerId, flow)
      .then(() => setRevision((current) => current + 1))
      .catch((error: unknown) => {
        setActionError(
          error instanceof Error
            ? error.message
            : "Sign-in failed. Start again."
        )
      })
  }, [identity, providerId])

  function refresh() {
    setLoading(true)
    setRevision((current) => current + 1)
  }

  async function start(accountId?: string) {
    setActionError("")
    setPending(true)
    try {
      const flow = await startProviderSignIn(providerId, accountId)
      if (identity) {
        window.location.assign(flow.authorization_url)
      } else {
        setSignIn(flow)
      }
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : "Unable to start sign-in."
      )
    } finally {
      setPending(false)
    }
  }

  async function finish() {
    if (!signIn) return
    setActionError("")
    let code: string | null
    let state: string | null
    try {
      const url = new URL(callback.trim())
      code = url.searchParams.get("code")
      state = url.searchParams.get("state")
      if (!code || !state) throw new Error()
    } catch {
      setActionError(
        "Paste the complete address from the provider’s sign-in tab."
      )
      return
    }
    setCallback("")
    setPending(true)
    try {
      await completeProviderSignIn(providerId, signIn.flow_id, { code, state })
      setSignIn(null)
      refresh()
    } catch (error) {
      setSignIn(null)
      setActionError(
        error instanceof Error ? error.message : "Sign-in failed. Start again."
      )
    } finally {
      setPending(false)
    }
  }

  async function confirmDisconnect() {
    if (!disconnect) return
    setActionError("")
    setPending(true)
    try {
      await disconnectProviderAccount(providerId, disconnect.id)
      setDisconnect(null)
      refresh()
    } catch (error) {
      setActionError(
        error instanceof Error
          ? error.message
          : "Unable to disconnect the account."
      )
    } finally {
      setPending(false)
    }
  }

  const accountCount = matrix?.accounts.length ?? 0
  return (
    <Card className="overflow-hidden">
      <CardHeader className="border-b bg-muted/10 px-4 py-4 sm:px-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg border bg-background text-muted-foreground">
              {identity ? <Users /> : <Activity />}
            </span>
            <div className="flex min-w-0 flex-col gap-1">
              <div className="flex flex-wrap items-center gap-2">
                <CardTitle className="text-base">
                  {identity ? "Linked identity" : `${oauth?.name ?? "Provider"} accounts`}
                </CardTitle>
                {matrix && <Badge variant="secondary">{accountCount} {accountCount === 1 ? "account" : "accounts"}</Badge>}
              </div>
              <CardDescription className="max-w-xl text-sm">
                {identity
                  ? "Linked accounts verify identity only."
                  : `${oauth?.summary ?? "Manage linked accounts and access."} ${matrix?.since ? `Usage since ${displayDate(matrix.since)}.` : ""}`}
              </CardDescription>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={loading}
              onClick={refresh}
            >
              <RotateCw data-icon="inline-start" />
              {identity ? "Refresh accounts" : "Refresh usage"}
            </Button>
            <Button
              size="sm"
              disabled={!available || pending}
              data-oai-siwc-button={
                kind === "chatgpt_identity" ? "" : undefined
              }
              onClick={() => void start()}
            >
              <Plus data-icon="inline-start" />
              {oauth?.connect ?? "Connect account"}
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="min-w-0">
        {loadError && (
          <p role="alert" className="text-sm text-destructive">
            {loadError}
          </p>
        )}
        {actionError && !signIn && !disconnect && (
          <p role="alert" className="mb-3 text-sm text-destructive">
            {actionError}
          </p>
        )}
        {loading && !matrix && (
          <p role="status" className="text-sm text-muted-foreground">
            Loading accounts…
          </p>
        )}
        {matrix && !available && (
          <p className="mb-3 text-sm text-muted-foreground">
            Provider sign-in is unavailable.
          </p>
        )}
        {matrix?.accounts.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No accounts connected.
          </p>
        )}
        {matrix && matrix.accounts.length > 0 && (
          <div className="overflow-hidden rounded-lg border">
          <Table
            aria-label={
              identity
                ? "Linked provider accounts"
                : "Provider accounts and usage"
            }
          >
            <TableHeader className="sticky top-0 z-10 bg-muted">
              <TableRow>
                <TableHead className="w-[24%] pl-4">{oauth ? `${oauth.issuer} account` : "Account"}</TableHead>
                {!identity && (
                  <>
                    <TableHead className="w-[43%]">Provider limits</TableHead>
                    <TableHead className="w-[27%]">Gateway usage · 7 days</TableHead>
                  </>
                )}
                <TableHead className="w-12 pr-4"><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {matrix.accounts.map((account) => (
                <TableRow key={account.id} className="align-top hover:bg-muted/20">
                  <TableCell className="min-w-48 py-5 pl-4 align-top whitespace-normal">
                    <div className="flex min-w-0 items-start gap-3">
                      <span className="flex size-9 shrink-0 items-center justify-center rounded-md border bg-muted/30 text-sm font-semibold">{account.label.slice(0, 1).toUpperCase()}</span>
                      <div className="flex min-w-0 flex-col items-start gap-2">
                      <span className="max-w-56 break-all font-medium leading-5">{account.label}</span>
                      <Badge
                        variant="outline"
                        className={account.status === "connected" ? "border-primary/20 bg-primary/5 text-primary" : ""}
                      >
                        {statusLabel[account.status]}
                      </Badge>
                      {account.cooldown_until && (
                        <span className="text-muted-foreground">
                          Until {displayDate(account.cooldown_until)}
                        </span>
                      )}
                      </div>
                    </div>
                  </TableCell>
                  {"gateway_usage" in account && (
                    <>
                      <TableCell className="min-w-56 py-4 align-top whitespace-normal">
                        <QuotaWindows windows={account.provider_quotas} kind={kind} />
                      </TableCell>
                      <TableCell className="min-w-48 py-4 align-top whitespace-normal">
                        <div className="flex flex-col gap-1.5 tabular-nums">
                          <div className="flex items-baseline gap-1.5">
                            <span className="text-base font-semibold tracking-tight">{displayNumber(account.gateway_usage.served_requests)}</span>
                            <span className="text-xs text-muted-foreground">requests</span>
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {displayNumber(account.gateway_usage.attempts)} attempts
                          </p>
                          <details className="group text-xs">
                            <summary className="w-fit cursor-pointer text-muted-foreground underline-offset-4 hover:underline">Token details</summary>
                            <div className="mt-1 flex flex-col gap-0.5 text-muted-foreground">
                              <span>Input: {displayNumber(account.gateway_usage.input_tokens)}</span>
                              <span>Output: {displayNumber(account.gateway_usage.output_tokens)}</span>
                            </div>
                          </details>
                        </div>
                      </TableCell>
                    </>
                  )}
                  <TableCell className="py-4 align-top">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button size="icon" variant="ghost" aria-label={`Actions for ${account.label}`} disabled={pending}>
                          <Ellipsis />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem disabled={!available} onClick={() => void start(account.id)}>
                          <RotateCw /> Reconnect
                        </DropdownMenuItem>
                        {account.status !== "disconnected" && (
                          <DropdownMenuItem variant="destructive" onClick={() => {
                            setActionError("")
                            setDisconnect(account)
                          }}>
                            <Unplug /> Disconnect
                          </DropdownMenuItem>
                        )}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          </div>
        )}
      </CardContent>
      <Dialog
        open={signIn !== null}
        onOpenChange={(open) => {
          if (!open && !pending) {
            setSignIn(null)
            setCallback("")
            setActionError("")
          }
        }}
      >
        <DialogContent className="w-[calc(100%-2rem)] max-w-lg gap-0 p-0">
          <DialogHeader className="pr-12">
            <DialogTitle>{oauth?.signInTitle ?? "Sign in to the provider"}</DialogTitle>
            <DialogDescription>
              {oauth?.signInDescription ?? "Open the provider sign-in page, then paste the address from that tab after signing in."}
              {signIn
                ? ` This sign-in expires at ${displayDate(signIn.expires_at)}.`
                : ""}
            </DialogDescription>
          </DialogHeader>
          {signIn && (
            <div className="flex flex-col items-start gap-3 px-5 py-5">
              <Button variant="outline" asChild>
                <a
                  href={signIn.authorization_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Open sign-in
                </a>
              </Button>
              <Label htmlFor="provider-callback">Address after sign-in</Label>
              <Input
                id="provider-callback"
                type="password"
                autoComplete="off"
                value={callback}
                onChange={(event) => setCallback(event.target.value)}
                disabled={pending}
              />
            </div>
          )}
          {actionError && signIn && (
            <p role="alert" className="text-sm text-destructive">
              {actionError}
            </p>
          )}
          <DialogFooter>
            <Button
              disabled={pending || !callback.trim()}
              onClick={() => void finish()}
            >
              Finish sign-in
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={disconnect !== null}
        onOpenChange={(open) => {
          if (!open && !pending) setDisconnect(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Disconnect {disconnect?.label}?</DialogTitle>
            <DialogDescription>
              The gateway will stop using this account. Its usage history stays
              available.
            </DialogDescription>
          </DialogHeader>
          {actionError && disconnect && (
            <p role="alert" className="text-sm text-destructive">
              {actionError}
            </p>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              disabled={pending}
              onClick={() => setDisconnect(null)}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={pending}
              onClick={() => void confirmDisconnect()}
            >
              Disconnect account
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}
