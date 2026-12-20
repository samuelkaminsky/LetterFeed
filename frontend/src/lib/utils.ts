import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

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

export function isToastedError(error: unknown): boolean {
  return Boolean(
    error && typeof error === "object" && "toasted" in error && error.toasted
  )
}
