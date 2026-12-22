import type { Newsletter, NewsletterCreate, NewsletterJobStatus } from "@/lib/api"
import { isValidEmail, isValidHttpUrl, normalizeTags } from "@/lib/utils"

export type MarkAsReadOption = "default" | "true" | "false"

export type BusyAction = null | "submit" | "delete" | "rotate" | "backfill" | "reprocess"

export interface NewsletterFormData {
  name: string
  slug: string
  is_active: boolean
  emails: string[]
  search_folder: string
  move_to_folder: string
  mark_as_read: MarkAsReadOption
  keep_in_folder: boolean
  extract_content: boolean
  tags: string
  subject_filter: string
  list_id_filter: string
  icon_url: string
  strip_before_text: string
  strip_after_text: string
  subject_strip_prefix: string
}

export type NewsletterValidationResult =
  | { ok: true; payload: NewsletterCreate }
  | { ok: false; error: string; invalidEmailMask?: boolean[] }

export function isSafeUnsubscribeUrl(url?: string | null): url is string {
  if (!url) {
    return false
  }
  const trimmed = url.trim()
  if (!trimmed) {
    return false
  }
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return Boolean(parsed.hostname)
    }
    if (parsed.protocol === "mailto:") {
      return trimmed.slice("mailto:".length).trim().length > 0
    }
    return false
  } catch {
    return false
  }
}

export function formatJobProgress(job: NewsletterJobStatus): string {
  const prefix = job.current_folder
    ? `Scanning ${job.current_folder}…`
    : job.kind === "backfill"
      ? "Backfilling…"
      : "Reprocessing…"
  if (job.kind === "backfill") {
    const skippedPart =
      job.skipped_existing > 0 ? `, ${job.skipped_existing} skipped` : ""
    return `${prefix} ${job.checked} checked, ${job.ingested} ingested${skippedPart}`
  }
  const addedPart = job.ingested > 0 ? `, ${job.ingested} added` : ""
  return `${prefix} ${job.checked} checked, ${job.updated} updated${addedPart}`
}

export function toMarkAsReadOption(value?: boolean | null): MarkAsReadOption {
  if (value === true) return "true"
  if (value === false) return "false"
  return "default"
}

export function getInitialFormState(
  newsletter: Newsletter | null | undefined,
  initialValues?: Partial<NewsletterCreate> | null
): NewsletterFormData {
  if (newsletter) {
    return {
      name: newsletter.name,
      slug: newsletter.slug || "",
      is_active: newsletter.is_active,
      emails: newsletter.senders.length > 0 ? newsletter.senders.map((s) => s.email) : [""],
      search_folder: newsletter.search_folder || "",
      move_to_folder: newsletter.move_to_folder || "",
      mark_as_read: toMarkAsReadOption(newsletter.mark_as_read),
      keep_in_folder: Boolean(newsletter.keep_in_folder),
      extract_content: newsletter.extract_content,
      tags: newsletter.tags ? newsletter.tags.join(", ") : "",
      subject_filter: newsletter.subject_filter || "",
      list_id_filter: newsletter.list_id_filter || "",
      icon_url: newsletter.icon_url || "",
      strip_before_text: newsletter.strip_before_text || "",
      strip_after_text: newsletter.strip_after_text || "",
      subject_strip_prefix: newsletter.subject_strip_prefix || "",
    }
  }
  return {
    name: initialValues?.name ?? "",
    slug: initialValues?.slug ?? "",
    is_active: initialValues?.is_active ?? true,
    emails:
      initialValues?.sender_emails && initialValues.sender_emails.length > 0
        ? [...initialValues.sender_emails]
        : [""],
    search_folder: initialValues?.search_folder ?? "",
    move_to_folder: initialValues?.move_to_folder ?? "",
    mark_as_read: toMarkAsReadOption(initialValues?.mark_as_read),
    keep_in_folder: Boolean(initialValues?.keep_in_folder),
    extract_content: Boolean(initialValues?.extract_content),
    tags: initialValues?.tags ? initialValues.tags.join(", ") : "",
    subject_filter: initialValues?.subject_filter ?? "",
    list_id_filter: initialValues?.list_id_filter ?? "",
    icon_url: initialValues?.icon_url ?? "",
    strip_before_text: initialValues?.strip_before_text ?? "",
    strip_after_text: initialValues?.strip_after_text ?? "",
    subject_strip_prefix: initialValues?.subject_strip_prefix ?? "",
  }
}

export function validateAndBuildNewsletterPayload(
  formData: NewsletterFormData
): NewsletterValidationResult {
  if (!formData.name.trim()) {
    return { ok: false, error: "Please enter a newsletter name." }
  }

  const trimmedEntries = formData.emails.map((email) => email.trim())
  const nonEmptyEmails = trimmedEntries.filter((email) => email.length > 0)

  if (nonEmptyEmails.length === 0) {
    return { ok: false, error: "Please enter at least one valid email address." }
  }

  const invalidEmails = nonEmptyEmails.filter((email) => !isValidEmail(email))
  if (invalidEmails.length > 0) {
    return {
      ok: false,
      error: `Please enter valid email address(es): ${invalidEmails.join(", ")}`,
      invalidEmailMask: trimmedEntries.map((email) => email.length > 0 && !isValidEmail(email)),
    }
  }

  const uniqueEmails = Array.from(
    nonEmptyEmails
      .reduce((acc, email) => {
        const normalized = email.toLowerCase()
        if (!acc.has(normalized)) {
          acc.set(normalized, email)
        }
        return acc
      }, new Map<string, string>())
      .values()
  )

  const trimmedIconUrl = formData.icon_url.trim()
  if (trimmedIconUrl && (trimmedIconUrl.length > 500 || !isValidHttpUrl(trimmedIconUrl))) {
    return {
      ok: false,
      error: "Feed Icon URL must be a valid http:// or https:// URL (max 500 characters).",
    }
  }

  const markAsReadValue =
    formData.mark_as_read === "true"
      ? true
      : formData.mark_as_read === "false"
        ? false
        : null

  return {
    ok: true,
    payload: {
      name: formData.name.trim(),
      slug: formData.slug.trim() || null,
      is_active: formData.is_active,
      sender_emails: uniqueEmails,
      search_folder: formData.search_folder || null,
      move_to_folder: formData.keep_in_folder ? null : formData.move_to_folder || null,
      mark_as_read: markAsReadValue,
      keep_in_folder: formData.keep_in_folder,
      extract_content: formData.extract_content,
      tags: normalizeTags(formData.tags.split(",")),
      subject_filter: formData.subject_filter.trim() || null,
      list_id_filter: formData.list_id_filter.trim() || null,
      icon_url: trimmedIconUrl || null,
      strip_before_text: formData.strip_before_text.trim() || null,
      strip_after_text: formData.strip_after_text.trim() || null,
      subject_strip_prefix: formData.subject_strip_prefix.trim() || null,
    },
  }
}
