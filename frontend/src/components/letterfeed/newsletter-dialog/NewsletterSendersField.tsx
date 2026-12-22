import { Plus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { isValidEmail } from "@/lib/utils"

export interface NewsletterSendersFieldProps {
  emails: string[]
  touchedEmails: boolean[]
  disabled: boolean
  onEmailChange: (index: number, value: string) => void
  onEmailBlur: (index: number) => void
  onAddEmail: () => void
  onRemoveEmail: (index: number) => void
}

export function NewsletterSendersField({
  emails,
  touchedEmails,
  disabled,
  onEmailChange,
  onEmailBlur,
  onAddEmail,
  onRemoveEmail,
}: NewsletterSendersFieldProps) {
  return (
    <div className="space-y-2">
      <Label>Email Addresses</Label>
      {emails.map((email, index) => {
        const trimmed = email.trim()
        const showEmailError =
          Boolean(touchedEmails[index]) && trimmed.length > 0 && !isValidEmail(trimmed)
        const errorId = `newsletter-email-error-${index}`
        return (
          <div key={index} className="space-y-1">
            <div className="flex gap-2">
              <Input
                value={email}
                onChange={(e) => onEmailChange(index, e.target.value)}
                onBlur={() => onEmailBlur(index)}
                placeholder="newsletter@example.com or *@example.com"
                type="text"
                aria-invalid={showEmailError}
                aria-describedby={showEmailError ? errorId : undefined}
                disabled={disabled}
              />
              {emails.length > 1 && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => onRemoveEmail(index)}
                  disabled={disabled}
                >
                  Remove
                </Button>
              )}
            </div>
            {showEmailError && (
              <p id={errorId} className="text-xs text-destructive">
                Enter a valid email address or wildcard pattern (for example, newsletter@example.com or *@example.com).
              </p>
            )}
          </div>
        )
      })}
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={onAddEmail}
        className="w-full bg-transparent"
        disabled={disabled}
      >
        <Plus className="w-4 h-4 mr-2" />
        Add Another Email
      </Button>
    </div>
  )
}
