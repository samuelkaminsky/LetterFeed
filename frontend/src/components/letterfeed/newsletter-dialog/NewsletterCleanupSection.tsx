import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import type { NewsletterFormData } from "./types"

export interface NewsletterCleanupSectionProps {
  formData: Pick<
    NewsletterFormData,
    | "tags"
    | "subject_filter"
    | "list_id_filter"
    | "icon_url"
    | "strip_before_text"
    | "strip_after_text"
    | "subject_strip_prefix"
    | "extract_content"
  >
  disabled: boolean
  onUpdate: (patch: Partial<NewsletterFormData>) => void
}

export function NewsletterCleanupSection({
  formData,
  disabled,
  onUpdate,
}: NewsletterCleanupSectionProps) {
  return (
    <>
      <div className="space-y-2">
        <Label htmlFor="tags">Tags (comma-separated)</Label>
        <Input
          id="tags"
          value={formData.tags}
          onChange={(e) => onUpdate({ tags: e.target.value })}
          placeholder="tech, weekly"
          disabled={disabled}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="subject_filter">Subject Filter (optional)</Label>
        <Input
          id="subject_filter"
          value={formData.subject_filter}
          onChange={(e) => onUpdate({ subject_filter: e.target.value })}
          placeholder="e.g. Weekly Digest"
          disabled={disabled}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="list_id_filter">List-ID Filter (optional)</Label>
        <Input
          id="list_id_filter"
          value={formData.list_id_filter}
          onChange={(e) => onUpdate({ list_id_filter: e.target.value })}
          placeholder="e.g. news.example.com"
          disabled={disabled}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="icon_url">Feed Icon URL (optional)</Label>
        <Input
          id="icon_url"
          type="url"
          value={formData.icon_url}
          onChange={(e) => onUpdate({ icon_url: e.target.value })}
          placeholder="https://example.com/favicon.ico"
          maxLength={500}
          disabled={disabled}
        />
      </div>

      <div className="space-y-2">
        <Label htmlFor="strip_before_text">Strip Content Before Text (optional)</Label>
        <Input
          id="strip_before_text"
          value={formData.strip_before_text}
          onChange={(e) => onUpdate({ strip_before_text: e.target.value })}
          placeholder="e.g. Top Stories"
          maxLength={200}
          aria-describedby="strip-before-text-hint"
          disabled={disabled}
        />
        <p id="strip-before-text-hint" className="text-xs text-muted-foreground">
          Content before this phrase is stripped from the top of each entry (the phrase itself is kept).
        </p>
      </div>

      <div className="space-y-2">
        <Label htmlFor="strip_after_text">Footer Cutoff Text (optional)</Label>
        <Input
          id="strip_after_text"
          value={formData.strip_after_text}
          onChange={(e) => onUpdate({ strip_after_text: e.target.value })}
          placeholder="e.g. Forwarded this email?"
          maxLength={200}
          aria-describedby="strip-after-text-hint"
          disabled={disabled}
        />
        <p id="strip-after-text-hint" className="text-xs text-muted-foreground">
          Content from this phrase onward is stripped from each entry.
        </p>
      </div>

      <div className="space-y-2">
        <Label htmlFor="subject_strip_prefix">Subject Prefix to Strip (optional)</Label>
        <Input
          id="subject_strip_prefix"
          value={formData.subject_strip_prefix}
          onChange={(e) => onUpdate({ subject_strip_prefix: e.target.value })}
          placeholder="e.g. [Weekly Digest]"
          maxLength={120}
          aria-describedby="subject-strip-prefix-hint"
          disabled={disabled}
        />
        <p id="subject-strip-prefix-hint" className="text-xs text-muted-foreground">
          Leading prefix is trimmed from entry titles.
        </p>
      </div>

      <div className="flex items-center space-x-2">
        <Checkbox
          id="extract-content"
          checked={formData.extract_content}
          onCheckedChange={(checked) => onUpdate({ extract_content: Boolean(checked) })}
          disabled={disabled}
        />
        <Label htmlFor="extract-content">Extract main content from emails</Label>
      </div>
    </>
  )
}
