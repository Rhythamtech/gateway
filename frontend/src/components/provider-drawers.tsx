import * as React from "react"

import { useIsMobile } from "@/hooks/use-mobile"
import {
  ApiError,
  createProvider,
  deleteProvider,
  disableProvider,
  listProviderLoginCapabilities,
  loginProviderNames,
  isIdentityProvider,
  updateProvider,
  type Provider,
  type ProviderInput,
  type ProviderKind,
  type LoginProviderKind,
  type ProviderProtocol,
  type ProviderUpdate,
} from "@/lib/auth"
import { validateCreditAmount } from "@/lib/credits"
import { IconPlus, IconX } from "@tabler/icons-react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerDescription,
  DrawerFooter,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Separator } from "@/components/ui/separator"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"

// Mirrors the backend alias validator: starts with a letter or digit and
// contains only letters, digits, ".", "_" or "-", with no "/" allowed.
const PROVIDER_ALIAS_PATTERN = "^[A-Za-z0-9][A-Za-z0-9._-]*$"

type HeaderRow = {
  name: string
  value: string
}

type ProviderFormDrawerProps = {
  open: boolean
  provider: Provider | null
  onClose: () => void
  onSaved: (provider: Provider) => void
}

export function ProviderFormDrawer({
  open,
  provider,
  onClose,
  onSaved,
}: ProviderFormDrawerProps) {
  const isMobile = useIsMobile()
  const isEdit = provider !== null

  const [kind, setKind] = React.useState<ProviderKind>(
    () => provider?.kind ?? "api_key"
  )
  const [available, setAvailable] = React.useState<LoginProviderKind[] | null>(
    null
  )
  const [capabilitiesFailed, setCapabilitiesFailed] = React.useState(false)
  const usesApiKey = kind === "api_key"
  const unconfiguredSignIns =
    available === null
      ? []
      : (Object.keys(loginProviderNames) as LoginProviderKind[])
          .filter((id) => !available.includes(id))
          .map((id) => loginProviderNames[id])

  React.useEffect(() => {
    if (!open || isEdit) return
    const controller = new AbortController()
    void listProviderLoginCapabilities(controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) {
          setCapabilitiesFailed(false)
          setAvailable([
            ...new Set(
              items.filter((item) => item.available).map((item) => item.kind)
            ),
          ])
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setCapabilitiesFailed(true)
      })
    return () => controller.abort()
  }, [open, isEdit])

  const [name, setName] = React.useState(() => provider?.name ?? "")
  const [alias, setAlias] = React.useState(() => provider?.aliases ?? "")
  const [baseUrl, setBaseUrl] = React.useState(() => provider?.base_url ?? "")
  const [initialCredits, setInitialCredits] = React.useState("")
  const [protocol, setProtocol] = React.useState<ProviderProtocol>(
    () => provider?.protocol ?? "openai"
  )
  const [apiKeyValue, setApiKeyValue] = React.useState("")
  const [headerRows, setHeaderRows] = React.useState<HeaderRow[]>([])
  const [clearApiKey, setClearApiKey] = React.useState(false)
  const [clearHeader, setClearHeader] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [pending, setPending] = React.useState(false)

  const aliasChanged =
    isEdit && alias.trim() !== "" && alias.trim() !== provider.aliases

  function addHeaderRow() {
    setHeaderRows((rows) => [...rows, { name: "", value: "" }])
  }

  function removeHeaderRow(index: number) {
    setHeaderRows((rows) => rows.filter((_, rowIndex) => rowIndex !== index))
  }

  function setHeaderRow(index: number, patch: Partial<HeaderRow>) {
    setHeaderRows((rows) =>
      rows.map((row, rowIndex) =>
        rowIndex === index ? { ...row, ...patch } : row
      )
    )
  }

  async function handleSubmit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault()
    const nextName = name.trim()
    const nextAlias = alias.trim()
    const nextBaseUrl = baseUrl.trim()
    const nextApiKey = apiKeyValue.trim()
    const filledHeaders = headerRows
      .map((row) => ({ name: row.name.trim(), value: row.value.trim() }))
      .filter((row) => row.name !== "" || row.value !== "")

    if (!nextName) {
      setError("Enter a provider name.")
      return
    }
    if (!nextAlias) {
      setError("Enter an alias.")
      return
    }
    if (usesApiKey && !nextBaseUrl) {
      setError("Enter a base URL.")
      return
    }
    if (!isEdit && !isIdentityProvider(kind) && initialCredits.trim() !== "") {
      const validatedCredits = validateCreditAmount(initialCredits)
      if (!validatedCredits.valid) {
        setError(validatedCredits.error)
        return
      }
    }
    if (usesApiKey && !isEdit && !nextApiKey) {
      setError("Enter an API key.")
      return
    }
    if (filledHeaders.some((row) => row.name === "" || row.value === "")) {
      setError("Enter both a name and a value for each custom header.")
      return
    }
    const headerNames = filledHeaders.map((row) => row.name.toLowerCase())
    if (new Set(headerNames).size !== headerNames.length) {
      setError("Custom header names must be unique.")
      return
    }

    setPending(true)
    setError(null)

    try {
      if (isEdit && provider) {
        const changes: ProviderUpdate = {}
        if (nextName !== provider.name) changes.name = nextName
        if (nextAlias !== provider.aliases) changes.aliases = nextAlias
        if (usesApiKey && nextBaseUrl !== provider.base_url)
          changes.base_url = nextBaseUrl
        if (usesApiKey && protocol !== provider.protocol)
          changes.protocol = protocol
        if (usesApiKey && clearApiKey) changes.api_key = ""
        else if (usesApiKey && nextApiKey) changes.api_key = nextApiKey
        if (usesApiKey && clearHeader) changes.custom_header = null
        else if (usesApiKey && filledHeaders.length > 0) {
          changes.custom_header = Object.fromEntries(
            filledHeaders.map((row) => [row.name, row.value])
          )
        }

        if (Object.keys(changes).length === 0) {
          setError("No changes to save.")
          setPending(false)
          return
        }

        onSaved(await updateProvider(provider.id, changes))
        return
      }

      const input: ProviderInput = {
        name: nextName,
        aliases: nextAlias,
        kind,
        ...(usesApiKey
          ? { base_url: nextBaseUrl, protocol, api_key: nextApiKey }
          : {}),
      }

      if (!isIdentityProvider(kind) && initialCredits.trim() !== "") {
        const validatedCredits = validateCreditAmount(initialCredits)
        if (validatedCredits.valid) {
          input.initial_credits = validatedCredits.normalized
        }
      }

      if (usesApiKey && filledHeaders.length > 0) {
        input.custom_header = Object.fromEntries(
          filledHeaders.map((row) => [row.name, row.value])
        )
      }

      onSaved(await createProvider(input))
    } catch (requestError) {
      setError(
        requestError instanceof ApiError
          ? requestError.message
          : "Unable to save the provider."
      )
    } finally {
      setPending(false)
    }
  }

  return (
    <Drawer
      direction={isMobile ? "bottom" : "right"}
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <DrawerContent>
        <DrawerHeader className="shrink-0 gap-1 border-b">
          <DrawerTitle>
            {isEdit ? "Edit provider" : "Create provider"}
          </DrawerTitle>
          <DrawerDescription>
            {isEdit
              ? "Update provider settings. Stored credentials are never returned."
              : "Register an upstream provider for the gateway."}
          </DrawerDescription>
        </DrawerHeader>
        <form
          id="provider-form"
          className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 py-2 text-sm"
          onSubmit={handleSubmit}
        >
          <div className="flex flex-col gap-3">
            <Label htmlFor="provider-name">Name</Label>
            <Input
              id="provider-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={255}
              required
              autoFocus={!isEdit}
            />
          </div>
          <div className="flex flex-col gap-3">
            <Label htmlFor="provider-alias">Alias</Label>
            <Input
              id="provider-alias"
              value={alias}
              onChange={(event) => setAlias(event.target.value)}
              pattern={PROVIDER_ALIAS_PATTERN}
              maxLength={64}
              required
            />
            <p className="text-xs text-muted-foreground">
              Starts with a letter or digit; may contain letters, digits,
              &quot;.&quot;, &quot;_&quot; or &quot;-&quot;. Used as the prefix
              for public model IDs.
            </p>
            {aliasChanged ? (
              <p className="text-xs text-amber-700 dark:text-amber-400">
                Changing the alias rewrites the public model ID of every synced
                model.
              </p>
            ) : null}
          </div>
          {!isEdit ? (
            <div className="flex flex-col gap-3">
              <Label htmlFor="provider-kind">Provider type</Label>
              <Select
                value={kind}
                onValueChange={(value) => setKind(value as ProviderKind)}
              >
                <SelectTrigger id="provider-kind" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="api_key">API key</SelectItem>
                  {available?.map((id) => (
                    <SelectItem key={id} value={id}>
                      {loginProviderNames[id]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {capabilitiesFailed ? (
                <p role="status" className="text-xs text-muted-foreground">
                  Could not check sign-in availability. Reopen this form to
                  retry.
                </p>
              ) : unconfiguredSignIns.length > 0 ? (
                <p className="text-xs text-muted-foreground">
                  {unconfiguredSignIns.join(" and ")}{" "}
                  {unconfiguredSignIns.length === 1 ? "requires" : "require"} a
                  registered OAuth client and callback URL on the gateway
                  server.
                </p>
              ) : null}
              {!usesApiKey && !isIdentityProvider(kind) ? (
                <p className="text-xs text-muted-foreground">
                  Create this provider first, then connect its {kind === "codex_login" ? "OpenAI Codex" : "Google Antigravity"} account from the provider details page.
                </p>
              ) : null}
            </div>
          ) : null}
          {usesApiKey ? (
            <>
              <div className="flex flex-col gap-3">
                <Label htmlFor="provider-protocol">Protocol</Label>
                <Select
                  value={protocol}
                  onValueChange={(value) =>
                    setProtocol(value as ProviderProtocol)
                  }
                >
                  <SelectTrigger id="provider-protocol" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="openai">OpenAI</SelectItem>
                    <SelectItem value="anthropic">Anthropic</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-3">
                <Label htmlFor="provider-base-url">Base URL</Label>
                <Input
                  id="provider-base-url"
                  value={baseUrl}
                  onChange={(event) => setBaseUrl(event.target.value)}
                  placeholder="https://api.example.com"
                  required
                />
              </div>
            </>
          ) : null}
          {!isEdit && !isIdentityProvider(kind) ? (
            <div className="flex flex-col gap-3">
              <Label htmlFor="provider-initial-credits">Initial credits</Label>
              <Input
                id="provider-initial-credits"
                inputMode="decimal"
                value={initialCredits}
                onChange={(event) => setInitialCredits(event.target.value)}
                placeholder="0"
              />
              <p className="text-xs text-muted-foreground">
                Optional credits granted to this provider&apos;s balance when it
                is created. Syncing models and configuring rates remain separate
                steps.
              </p>
            </div>
          ) : null}
          {usesApiKey ? (
            <>
              <Separator />
              <div className="flex flex-col gap-3">
                <Label htmlFor="provider-api-key">
                  {isEdit && provider.has_api_key
                    ? "Replace API key"
                    : "API key"}
                </Label>
                <Input
                  id="provider-api-key"
                  type="password"
                  autoComplete="new-password"
                  value={apiKeyValue}
                  onChange={(event) => setApiKeyValue(event.target.value)}
                  placeholder={
                    isEdit && provider.has_api_key
                      ? "Leave blank to keep the stored key"
                      : undefined
                  }
                  required={!isEdit}
                />
                {isEdit && provider.has_api_key ? (
                  <label className="flex items-center gap-2 text-xs text-muted-foreground">
                    <Checkbox
                      checked={clearApiKey}
                      onCheckedChange={(value) =>
                        setClearApiKey(value === true)
                      }
                    />
                    Clear stored API key
                  </label>
                ) : null}
              </div>
              <div className="flex flex-col gap-3">
                <div className="flex items-center justify-between">
                  <Label htmlFor="provider-headers">Custom headers</Label>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={addHeaderRow}
                  >
                    <IconPlus />
                    Add header
                  </Button>
                </div>
                {headerRows.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    Optional. Sent with every request to this provider
                    {isEdit
                      ? "; adding headers replaces any stored headers."
                      : "."}
                  </p>
                ) : (
                  <div className="flex flex-col gap-2">
                    {headerRows.map((row, index) => (
                      <div
                        className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-2"
                        key={index}
                      >
                        <Input
                          aria-label={`Header ${index + 1} name`}
                          value={row.name}
                          onChange={(event) =>
                            setHeaderRow(index, { name: event.target.value })
                          }
                          placeholder="Name"
                        />
                        <Input
                          aria-label={`Header ${index + 1} value`}
                          value={row.value}
                          onChange={(event) =>
                            setHeaderRow(index, { value: event.target.value })
                          }
                          placeholder="Value"
                        />
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          className="text-muted-foreground"
                          onClick={() => removeHeaderRow(index)}
                        >
                          <IconX />
                          <span className="sr-only">
                            Remove header {index + 1}
                          </span>
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
                {isEdit && provider.has_custom_header ? (
                  <label className="flex items-center gap-2 text-xs text-muted-foreground">
                    <Checkbox
                      checked={clearHeader}
                      onCheckedChange={(value) =>
                        setClearHeader(value === true)
                      }
                    />
                    Clear stored custom headers
                  </label>
                ) : null}
              </div>
            </>
          ) : null}
          {error ? (
            <p className="text-sm text-destructive" role="alert">
              {error}
            </p>
          ) : null}
        </form>
        <DrawerFooter
          className="shrink-0 border-t"
          style={{
            paddingBottom: "calc(1rem + env(safe-area-inset-bottom))",
          }}
        >
          <Button type="submit" form="provider-form" disabled={pending}>
            {pending
              ? isEdit
                ? "Saving…"
                : "Creating…"
              : isEdit
                ? "Save changes"
                : "Create provider"}
          </Button>
          <DrawerClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DrawerClose>
        </DrawerFooter>
      </DrawerContent>
    </Drawer>
  )
}

type ProviderAction = "disable" | "delete"

type ProviderActionDrawerProps = {
  action: ProviderAction
  provider: Provider
  onClose: () => void
  onDone: () => void
}

export function ProviderActionDrawer({
  action,
  provider,
  onClose,
  onDone,
}: ProviderActionDrawerProps) {
  const isMobile = useIsMobile()
  const [error, setError] = React.useState<string | null>(null)
  const [pending, setPending] = React.useState(false)
  const [deleteConflict, setDeleteConflict] = React.useState(false)

  async function handleConfirm() {
    setPending(true)
    setError(null)

    try {
      if (action === "disable") {
        await disableProvider(provider.id)
      } else {
        await deleteProvider(provider.id)
      }
      onDone()
    } catch (requestError) {
      if (
        action === "delete" &&
        requestError instanceof ApiError &&
        requestError.status === 409
      ) {
        setDeleteConflict(true)
      }
      setError(
        requestError instanceof ApiError
          ? requestError.message
          : "Unable to complete the action."
      )
    } finally {
      setPending(false)
    }
  }

  async function handleDisableInstead() {
    setPending(true)
    setError(null)

    try {
      await disableProvider(provider.id)
      onDone()
    } catch (requestError) {
      setError(
        requestError instanceof ApiError
          ? requestError.message
          : "Unable to disable the provider."
      )
    } finally {
      setPending(false)
    }
  }

  return (
    <Drawer
      direction={isMobile ? "bottom" : "right"}
      open={true}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <DrawerContent>
        <DrawerHeader className="gap-1">
          <DrawerTitle>
            {action === "disable"
              ? `Disable “${provider.name}”?`
              : `Delete “${provider.name}” permanently?`}
          </DrawerTitle>
          <DrawerDescription>
            {action === "disable"
              ? "The provider's models stop resolving for inference. Stored configuration is kept and the provider can be re-enabled."
              : "This removes the provider and all of its synced models. This cannot be undone."}
          </DrawerDescription>
        </DrawerHeader>
        {error ? (
          <p className="px-4 text-sm text-destructive" role="alert">
            {error}
          </p>
        ) : null}
        {deleteConflict ? (
          <p className="px-4 text-xs text-muted-foreground">
            The provider keeps its credit history and configured rates, so it
            cannot be deleted. Disabling stops its models from resolving for
            inference while preserving the record.
          </p>
        ) : null}
        <DrawerFooter>
          {deleteConflict ? (
            <Button
              type="button"
              onClick={handleDisableInstead}
              disabled={pending}
            >
              {pending ? "Disabling…" : "Disable provider instead"}
            </Button>
          ) : (
            <Button
              type="button"
              variant={action === "delete" ? "destructive" : "default"}
              onClick={handleConfirm}
              disabled={pending}
            >
              {pending
                ? action === "disable"
                  ? "Disabling…"
                  : "Deleting…"
                : action === "disable"
                  ? "Disable provider"
                  : "Delete provider"}
            </Button>
          )}
          <DrawerClose asChild>
            <Button type="button" variant="outline">
              Cancel
            </Button>
          </DrawerClose>
        </DrawerFooter>
      </DrawerContent>
    </Drawer>
  )
}
