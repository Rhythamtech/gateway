
export function getUserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"
  } catch {
    return "UTC"
  }
}

export function parseApiTimestamp(
  value: string | null | undefined
): Date | null {
  if (value === null || value === undefined) return null
  const text = value.trim()
  if (!text) return null
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(text)
  const date = new Date(hasZone ? text : `${text}Z`)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatTimestampInDeviceZone(date: Date): string {
  return date.toLocaleString("en-US", { timeZone: getUserTimeZone() })
}
