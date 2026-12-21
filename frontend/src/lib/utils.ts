import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"
import type { Newsletter } from "./api"

export const STALE_NEWSLETTER_DAYS = 30
const MS_PER_DAY = 86_400_000

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

const DOMAIN_REGEX = /^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?\.)+(?:[a-zA-Z]{2,}|xn--[a-zA-Z0-9-]{2,})$/

export function isValidEmail(email: string): boolean {
  if (!email || /\s/.test(email)) {
    return false
  }
  const parts = email.split("@")
  if (parts.length !== 2) {
    return false
  }
  const [localPart, domain] = parts
  if (!localPart || !domain || domain.includes("*")) {
    return false
  }
  return DOMAIN_REGEX.test(domain)
}

export function isValidHttpUrl(value?: string | null): boolean {
  if (!value) {
    return false
  }
  const trimmed = value.trim()
  if (!/^https?:\/\//i.test(trimmed)) {
    return false
  }
  try {
    const parsed = new URL(trimmed)
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      Boolean(parsed.hostname)
    )
  } catch {
    return false
  }
}

export function normalizeTags(tags?: string[] | null): string[] {
  if (!tags || tags.length === 0) {
    return []
  }
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of tags) {
    const trimmed = raw.trim()
    if (!trimmed) continue
    const key = trimmed.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      result.push(trimmed)
    }
  }
  return result
}

export function formatDateTime(value?: string | null): string {
  if (!value) {
    return "Never"
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return "Unknown"
  }
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  })
}

export function isNewsletterStale(
  newsletter: Pick<Newsletter, "is_active" | "last_received_at">,
  nowMs?: number
): boolean {
  if (!newsletter.is_active || !newsletter.last_received_at) {
    return false
  }
  const parsedMs = Date.parse(newsletter.last_received_at)
  if (Number.isNaN(parsedMs)) {
    return false
  }
  const referenceMs = nowMs ?? Date.now()
  return referenceMs - parsedMs > STALE_NEWSLETTER_DAYS * MS_PER_DAY
}

export function formatDuration(
  startedAt?: string | null,
  finishedAt?: string | null
): string | null {
  if (!startedAt || !finishedAt) {
    return null
  }
  const startMs = Date.parse(startedAt)
  const finishMs = Date.parse(finishedAt)
  if (Number.isNaN(startMs) || Number.isNaN(finishMs)) {
    return null
  }
  const diffMs = finishMs - startMs
  if (diffMs < 0) {
    return null
  }
  if (diffMs < 1000) {
    return `${Math.round(diffMs)}ms`
  }
  const tenthsOfSeconds = Math.round(diffMs / 100)
  if (tenthsOfSeconds < 600) {
    return tenthsOfSeconds % 10 === 0
      ? `${tenthsOfSeconds / 10}s`
      : `${(tenthsOfSeconds / 10).toFixed(1)}s`
  }
  const totalSeconds = Math.round(diffMs / 1000)
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  if (hours > 0) {
    return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`
  }
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`
}

export function isToastedError(error: unknown): boolean {
  return Boolean(
    error && typeof error === "object" && "toasted" in error && error.toasted
  )
}
