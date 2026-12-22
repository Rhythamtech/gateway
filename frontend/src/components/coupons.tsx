import * as React from "react"
import { toast } from "sonner"
import {
  createCoupon,
  listCoupons,
  updateCoupon,
  type Coupon,
  type CouponPage,
} from "@/lib/auth"
import { formatCredits } from "@/lib/credits"
import { formatTimestampInDeviceZone, parseApiTimestamp } from "@/lib/datetime"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { DateTimePicker } from "@/components/ui/date-time-picker"
import {
  Field,
  FieldGroup,
  FieldLabel,
  FieldDescription,
  FieldError,
} from "@/components/ui/field"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Skeleton } from "@/components/ui/skeleton"
import { CouponHistory } from "@/components/coupon-history"
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Plus,
  RefreshCw,
  Ticket,
} from "lucide-react"

function message(error: unknown) {
  return error instanceof Error
    ? error.message
    : "Request failed. Please retry."
}
function dateLabel(value: string | null | undefined) {
  if (!value) return "—"
  const date = parseApiTimestamp(value)
  return date === null ? value : formatTimestampInDeviceZone(date)
}
function availability(coupon: Coupon) {
  if (!coupon.enabled) return "Disabled"
  const start = parseApiTimestamp(coupon.starts_at)
  if (start && start.getTime() > Date.now()) return "Scheduled"
  const expiry = parseApiTimestamp(coupon.expires_at)
  if (expiry && expiry.getTime() <= Date.now()) return "Expired"
  if (
    coupon.max_redemptions !== null &&
    coupon.redemption_count >= coupon.max_redemptions
  )
    return "Exhausted"
  return "Available"
}

function CouponStatusBadge({ status }: { status: string }) {
  const colors =
    status === "Available"
      ? "border-emerald-600/25 bg-emerald-600/8 text-emerald-800 dark:text-emerald-300"
      : status === "Scheduled"
        ? "border-sky-600/25 bg-sky-600/8 text-sky-800 dark:text-sky-300"
        : "bg-muted/50 text-muted-foreground"
  return (
    <Badge variant="outline" className={colors}>
      <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
      {status}
    </Badge>
  )
}

function CopyButton({
  value,
  label = "Copy code",
  accessibleLabel = label,
}: {
  value: string
  label?: string
  accessibleLabel?: string
}) {
  const [copied, setCopied] = React.useState(false)
  React.useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 1800)
    return () => window.clearTimeout(timer)
  }, [copied])
  return (
    <Button
      variant="ghost"
      size="sm"
      className="shrink-0 text-muted-foreground hover:text-foreground"
      aria-label={copied ? "Copied" : accessibleLabel}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value)
          setCopied(true)
          toast.success("Copied to clipboard.")
        } catch {
          toast.error("Unable to copy. Select and copy the text instead.")
        }
      }}
    >
      {copied ? (
        <Check className="size-3.5 text-emerald-600 dark:text-emerald-400" />
      ) : (
        <Copy className="size-3.5" />
      )}
      <span>{copied ? "Copied" : label}</span>
    </Button>
  )
}

function CouponOverviewSheet({
  coupon,
  onClose,
  onUpdate,
  restoreFocus,
}: {
  coupon: Coupon
  onClose: () => void
  onUpdate: () => void
  restoreFocus: () => void
}) {
  const [saving, setSaving] = React.useState(false)
  const [current, setCurrent] = React.useState(coupon)

  async function save(
    changes: Parameters<typeof updateCoupon>[1],
    success: string
  ) {
    if (saving) return
    setSaving(true)
    try {
      const updated = await updateCoupon(current.id, changes)
      setCurrent(updated)
      onUpdate()
      toast.success(success)
    } catch (error) {
      toast.error(message(error))
    } finally {
      setSaving(false)
    }
  }

  const facts = [
    ["Credits per redemption", formatCredits(current.credits)],
    [
      "Redemptions",
      `${current.redemption_count} / ${current.max_redemptions ?? "Unlimited"}`,
    ],
    ["Redemptions per user", current.per_user_limit],
    ["Starts", dateLabel(current.starts_at)],
    [
      "Expires",
      current.expires_at ? dateLabel(current.expires_at) : "No expiration",
    ],
  ]

  return (
    <Sheet
      open
      onOpenChange={(open) => {
        if (!open && !saving) onClose()
      }}
    >
      <SheetContent
        className="w-full gap-0 motion-reduce:animate-none sm:max-w-2xl"
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          restoreFocus()
        }}
      >
        <SheetHeader className="border-b px-5 py-5 pr-12 sm:px-6 sm:pr-12">
          <SheetTitle>Coupon details</SheetTitle>
          <SheetDescription className="wrap-anywhere">
            {current.name}
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 space-y-6 overflow-y-auto p-5 sm:p-6">
          <div className="rounded-xl border bg-muted/25">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2 p-4">
              <code className="min-w-0 text-xl font-semibold tracking-tight wrap-anywhere">
                {current.code}
              </code>
              <CopyButton value={current.code} />
              <div className="sm:ml-auto">
                <CouponStatusBadge status={availability(current)} />
              </div>
            </div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-t border-dashed px-4 py-3 sm:grid-cols-3">
              {facts.map(([label, value]) => (
                <div key={label} className="min-w-0">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="mt-0.5 text-sm font-medium tabular-nums">
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          </div>

          <Tabs defaultValue="redemptions" className="min-w-0">
            <TabsList aria-label="Coupon details sections">
              <TabsTrigger value="redemptions">Redemptions</TabsTrigger>
              <TabsTrigger value="settings">Settings</TabsTrigger>
              <TabsTrigger value="metadata">Metadata</TabsTrigger>
            </TabsList>
            <TabsContent value="redemptions">
              <CouponHistory couponId={current.id} />
            </TabsContent>
            <TabsContent
              value="settings"
              className="space-y-5 rounded-lg border p-4"
            >
              <form
                onSubmit={(event) => {
                  event.preventDefault()
                  const name = String(
                    new FormData(event.currentTarget).get("name") ?? ""
                  ).trim()
                  if (name) void save({ name }, "Coupon name updated")
                }}
              >
                <Field>
                  <FieldLabel htmlFor="coupon-sheet-name">Name</FieldLabel>
                  <Input
                    key={current.name}
                    id="coupon-sheet-name"
                    name="name"
                    defaultValue={current.name}
                    required
                    maxLength={150}
                    disabled={saving}
                  />
                  <Button
                    type="submit"
                    size="sm"
                    disabled={saving}
                    className="self-start"
                  >
                    Save name
                  </Button>
                </Field>
              </form>
              <div className="border-t pt-4">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={saving}
                  onClick={() =>
                    void save(
                      { enabled: !current.enabled },
                      current.enabled ? "Coupon disabled" : "Coupon enabled"
                    )
                  }
                >
                  {current.enabled ? "Disable coupon" : "Enable coupon"}
                </Button>
              </div>
            </TabsContent>
            <TabsContent value="metadata" className="rounded-lg border p-4">
              <dl className="grid gap-4 text-sm sm:grid-cols-2">
                <div className="sm:col-span-2">
                  <dt className="text-muted-foreground">Coupon ID</dt>
                  <dd className="flex flex-wrap items-center gap-1">
                    <code className="min-w-0 wrap-anywhere">{current.id}</code>
                    <CopyButton
                      value={current.id}
                      label="Copy ID"
                      accessibleLabel="Copy coupon ID"
                    />
                  </dd>
                </div>
                <div className="sm:col-span-2">
                  <dt className="text-muted-foreground">Created by</dt>
                  <dd className="font-mono wrap-anywhere">
                    {current.created_by}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Created</dt>
                  <dd>{dateLabel(current.created_at)}</dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Last updated</dt>
                  <dd>{dateLabel(current.updated_at)}</dd>
                </div>
              </dl>
            </TabsContent>
          </Tabs>
        </div>
      </SheetContent>
    </Sheet>
  )
}

export function CouponsContent() {
  const [page, setPage] = React.useState(1)
  const [revision, setRevision] = React.useState(0)
  const [selected, setSelected] = React.useState<Coupon | null>(null)
  const heading = React.useRef<HTMLHeadingElement>(null)
  const detailsTrigger = React.useRef<HTMLButtonElement | null>(null)
  const key = `${page}:${revision}`
  const [result, setResult] = React.useState<{
    key: string
    data?: CouponPage<Coupon>
    error?: string
  } | null>(null)
  const loading = result?.key !== key
  const data = result?.data?.page === page ? result.data : undefined
  const error = loading ? "" : result?.error

  React.useEffect(() => {
    let active = true
    listCoupons(page)
      .then((data) => {
        if (active) setResult({ key, data })
      })
      .catch((error: unknown) => {
        if (active) setResult({ key, error: message(error) })
      })
    return () => {
      active = false
    }
  }, [page, key])

  function refresh() {
    setRevision((value) => value + 1)
  }

  return (
    <div className="min-w-0 space-y-6 pb-8">
      <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
        <div>
          <h1
            ref={heading}
            tabIndex={-1}
            className="text-3xl font-semibold tracking-tight outline-none"
          >
            Credit coupons
          </h1>
          {data && (
            <p className="mt-1 text-sm text-muted-foreground">
              {data.total.toLocaleString()}{" "}
              {data.total === 1 ? "coupon" : "coupons"}
            </p>
          )}
        </div>
        <CreateCoupon
          onCreated={() => {
            setPage(1)
            refresh()
          }}
        />
      </header>

      <section
        aria-label="Coupon inventory"
        aria-busy={loading}
        className="overflow-hidden rounded-xl border bg-card"
      >
        {loading && !data ? (
          <div aria-label="Loading coupons" className="space-y-3 p-4">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
        ) : error ? (
          <div role="alert" className="px-5 py-8">
            <p className="font-medium">Could not load coupons</p>
            <p className="mt-1 text-sm text-muted-foreground">{error}</p>
            <Button
              variant="outline"
              size="sm"
              className="mt-4"
              onClick={refresh}
            >
              Try again
            </Button>
          </div>
        ) : data?.items.length ? (
          <ul role="list" className="divide-y">
            {data.items.map((coupon) => (
              <li
                key={coupon.id}
                className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-2 px-3 py-3 sm:gap-x-4 sm:px-4"
              >
                <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
                  <code className="max-w-full rounded-sm bg-muted px-1.5 py-0.5 text-sm font-semibold wrap-anywhere">
                    {coupon.code}
                  </code>
                  <span className="min-w-0 text-sm wrap-anywhere text-muted-foreground">
                    {coupon.name}
                  </span>
                </div>
                <div className="flex items-center gap-0.5">
                  <CopyButton
                    value={coupon.code}
                    label="Copy"
                    accessibleLabel={`Copy code ${coupon.code}`}
                  />
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Details for ${coupon.code}`}
                    onClick={(event) => {
                      detailsTrigger.current = event.currentTarget
                      setSelected(coupon)
                    }}
                  >
                    Details
                    <ChevronRight aria-hidden="true" />
                  </Button>
                </div>
                <div className="col-span-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground tabular-nums">
                  <CouponStatusBadge status={availability(coupon)} />
                  <span className="min-w-0 wrap-anywhere">
                    {formatCredits(coupon.credits)} credits
                    <span className="sr-only"> per redemption</span>
                  </span>
                  <span>
                    {coupon.redemption_count} redeemed
                    {coupon.max_redemptions === null
                      ? " · Unlimited"
                      : ` of ${coupon.max_redemptions}`}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <div className="grid justify-items-center gap-2 px-5 py-12 text-center">
            <Ticket
              aria-hidden="true"
              className="mb-1 size-6 text-muted-foreground"
            />
            <p className="font-medium">
              {page === 1 ? "No coupons yet" : "No coupons on this page"}
            </p>
            {page === 1 && (
              <p className="text-sm text-muted-foreground">
                Use New coupon to create a credit code.
              </p>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 border-t bg-muted/25 px-4 py-3">
          <Button
            variant="ghost"
            size="sm"
            onClick={refresh}
            disabled={loading}
          >
            <RefreshCw aria-hidden="true" />
            Refresh
          </Button>
          <nav
            aria-label="Coupon pagination"
            className="flex flex-wrap items-center gap-2"
          >
            <Button
              variant="outline"
              size="icon-sm"
              aria-label="Previous page"
              disabled={loading || page === 1}
              onClick={() => setPage(page - 1)}
            >
              <ChevronLeft aria-hidden="true" />
            </Button>
            <span
              aria-live="polite"
              className="min-w-16 text-center text-sm text-muted-foreground tabular-nums"
            >
              Page {page}
              {data && data.total > 0
                ? ` of ${Math.ceil(data.total / data.page_size)}`
                : ""}
            </span>
            <Button
              variant="outline"
              size="icon-sm"
              aria-label="Next page"
              disabled={
                loading ||
                !!error ||
                !data ||
                page * data.page_size >= data.total
              }
              onClick={() => setPage(page + 1)}
            >
              <ChevronRight aria-hidden="true" />
            </Button>
          </nav>
        </div>
      </section>
      {selected && (
        <CouponOverviewSheet
          key={selected.id}
          coupon={selected}
          onClose={() => setSelected(null)}
          onUpdate={refresh}
          restoreFocus={() => {
            if (detailsTrigger.current?.isConnected)
              detailsTrigger.current.focus()
            else heading.current?.focus()
          }}
        />
      )}
    </div>
  )
}

const couponCodeMaxLength = 7

function CreateCoupon({ onCreated }: { onCreated: () => void }) {
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState("")
  const [open, setOpen] = React.useState(false)
  const [created, setCreated] = React.useState<Coupon | null>(null)
  const [code, setCode] = React.useState("")
  const [expiresAt, setExpiresAt] = React.useState<Date | null>(null)

  function generateCode() {
    const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    const bytes = crypto.getRandomValues(new Uint8Array(couponCodeMaxLength))
    const generatedCode = Array.from(
      bytes,
      (byte) => alphabet[byte % alphabet.length]
    ).join("")
    setCode(generatedCode)
  }

  async function submit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const values = new FormData(event.currentTarget)
    const value = (name: string) => String(values.get(name) ?? "").trim()

    const now = new Date()
    if (expiresAt && expiresAt.getTime() <= now.getTime()) {
      setError("Expiry must be after start time")
      return
    }

    setBusy(true)
    setError("")
    try {
      const coupon = await createCoupon({
        code: value("code"),
        name: value("name"),
        credits: value("credits"),
        enabled: true,
        starts_at: now.toISOString(),
        expires_at: expiresAt ? expiresAt.toISOString() : null,
        max_redemptions: value("max_redemptions")
          ? Number(value("max_redemptions"))
          : null,
        per_user_limit: Number(value("per_user_limit")),
      })
      setCreated(coupon)
      onCreated()
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy(false)
    }
  }
  function changeOpen(nextOpen: boolean) {
    if (busy) return
    if (nextOpen) {
      setCreated(null)
      setCode("")
      setExpiresAt(null)
      setError("")
    }
    setOpen(nextOpen)
  }

  return (
    <Sheet open={open} onOpenChange={changeOpen}>
      <SheetTrigger asChild>
        <Button>
          <Plus aria-hidden="true" />
          New coupon
        </Button>
      </SheetTrigger>
      <SheetContent className="w-full gap-0 motion-reduce:animate-none sm:max-w-lg">
        <SheetHeader className="border-b px-5 py-5 pr-12 sm:px-6 sm:pr-12">
          <SheetTitle
            key={created ? "created" : "new"}
            tabIndex={created ? -1 : undefined}
            ref={
              created
                ? (element) => {
                    element?.focus()
                  }
                : undefined
            }
          >
            {created ? "Coupon created" : "New coupon"}
          </SheetTitle>
          <SheetDescription>
            {created
              ? "Copy the code to share it."
              : "The coupon becomes active as soon as you create it."}
          </SheetDescription>
        </SheetHeader>
        {created ? (
          <>
            <div className="min-h-0 flex-1 overflow-y-auto p-5 sm:p-6">
              <div className="rounded-xl border bg-muted/25">
                <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                  <code className="min-w-0 text-2xl font-semibold tracking-tight wrap-anywhere">
                    {created.code}
                  </code>
                  <CopyButton value={created.code} />
                </div>
                <div className="border-t border-dashed px-4 py-3">
                  <p className="text-sm font-medium wrap-anywhere">
                    {created.name}
                  </p>
                  <p className="text-sm text-muted-foreground">
                    {formatCredits(created.credits)} credits per redemption
                  </p>
                </div>
              </div>
            </div>
            <SheetFooter className="border-t px-5 sm:px-6">
              <Button onClick={() => changeOpen(false)}>Done</Button>
            </SheetFooter>
          </>
        ) : (
          <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
            <div className="min-h-0 flex-1 overflow-y-auto p-5 sm:p-6">
              <FieldGroup>
                <Field>
                  <FieldLabel htmlFor="new-coupon-code">Code</FieldLabel>
                  <div className="flex flex-wrap gap-2">
                    <Input
                      id="new-coupon-code"
                      name="code"
                      value={code}
                      onChange={(event) => setCode(event.target.value)}
                      required
                      minLength={3}
                      maxLength={couponCodeMaxLength}
                      pattern="[A-Za-z0-9_\-]+"
                      autoCapitalize="characters"
                      spellCheck={false}
                      aria-describedby="coupon-code-hint"
                      disabled={busy}
                      className="min-w-28 flex-1 font-mono"
                    />
                    <Button
                      type="button"
                      variant="outline"
                      onClick={generateCode}
                      disabled={busy}
                    >
                      Generate code
                    </Button>
                  </div>
                  <FieldDescription id="coupon-code-hint">
                    3–{couponCodeMaxLength} letters, digits, hyphens or
                    underscores.
                  </FieldDescription>
                </Field>
                <Field>
                  <FieldLabel htmlFor="new-coupon-name">Name</FieldLabel>
                  <Input
                    id="new-coupon-name"
                    name="name"
                    required
                    maxLength={150}
                    disabled={busy}
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="new-coupon-credits">
                    Credits per redemption
                  </FieldLabel>
                  <Input
                    id="new-coupon-credits"
                    name="credits"
                    required
                    inputMode="decimal"
                    pattern="[0-9]+(\.[0-9]{1,6})?"
                    disabled={busy}
                  />
                </Field>
                <div className="grid gap-5 sm:grid-cols-2">
                  <Field>
                    <FieldLabel htmlFor="new-coupon-max">
                      Global redemption limit
                    </FieldLabel>
                    <Input
                      id="new-coupon-max"
                      name="max_redemptions"
                      type="number"
                      min={1}
                      max={2147483647}
                      step={1}
                      placeholder="Unlimited"
                      disabled={busy}
                    />
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="new-coupon-per-user">
                      Redemptions per user
                    </FieldLabel>
                    <Input
                      id="new-coupon-per-user"
                      name="per_user_limit"
                      type="number"
                      required
                      min={1}
                      max={2147483647}
                      step={1}
                      defaultValue={1}
                      disabled={busy}
                    />
                  </Field>
                </div>
                <Field>
                  <FieldLabel htmlFor="new-coupon-expiry">
                    Expiration (optional)
                  </FieldLabel>
                  <DateTimePicker
                    id="new-coupon-expiry"
                    value={expiresAt}
                    onChange={setExpiresAt}
                    disabled={busy}
                    minDate={new Date()}
                    placeholder="No expiration"
                  />
                </Field>
              </FieldGroup>
            </div>
            <SheetFooter className="border-t px-5 sm:px-6">
              {error && <FieldError role="alert">{error}</FieldError>}
              <Button type="submit" disabled={busy}>
                {busy ? "Creating…" : "Create coupon"}
              </Button>
            </SheetFooter>
          </form>
        )}
      </SheetContent>
    </Sheet>
  )
}
