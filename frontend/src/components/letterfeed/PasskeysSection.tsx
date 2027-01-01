"use client"

import { useContext, useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Check, KeyRound, Loader2, Pencil, Plus, Trash2, X } from "lucide-react"
import {
  type PasskeySummary,
  deletePasskey,
  getHttpStatus,
  getPasskeyRegistrationOptions,
  getPasskeys,
  renamePasskey,
  verifyPasskeyRegistration,
} from "@/lib/api"
import { AuthContext } from "@/contexts/AuthContext"
import {
  extractRpIdFromCreationOptions,
  formatWebAuthnClientError,
  getPasskeyCapabilities,
  parseCreationOptions,
  serializeCredential,
  signalAllAcceptedCredentials,
  signalUnknownCredential,
} from "@/lib/passkeys"
import { formatDateTime, isToastedError } from "@/lib/utils"
import { toast } from "sonner"

export interface PasskeyServerMeta {
  rpId: string
  userId: string
}

interface PasskeysSectionProps {
  isOpen: boolean
  isAuthConfigured: boolean
  disabled?: boolean
  onMetaLoaded?: (meta: PasskeyServerMeta | null) => void
  onEditingChange?: (editing: boolean) => void
  cancelEditToken?: number
}

export function PasskeysSection({
  isOpen,
  isAuthConfigured,
  disabled = false,
  onMetaLoaded,
  onEditingChange,
  cancelEditToken = 0,
}: PasskeysSectionProps) {
  const auth = useContext(AuthContext)
  const setPasskeysEnabled = auth?.setPasskeysEnabled

  const [passkeys, setPasskeys] = useState<PasskeySummary[]>([])
  const [meta, setMeta] = useState<PasskeyServerMeta | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [isRegistering, setIsRegistering] = useState(false)
  const [newPasskeyName, setNewPasskeyName] = useState("")
  const [canCreatePasskey, setCanCreatePasskey] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingName, setEditingName] = useState("")
  const [busyId, setBusyId] = useState<string | null>(null)

  const [prevOpen, setPrevOpen] = useState(isOpen)
  if (prevOpen !== isOpen) {
    setPrevOpen(isOpen)
    if (isOpen) {
      setIsLoading(isAuthConfigured)
      setEditingId(null)
      setEditingName("")
      setNewPasskeyName("")
    }
  }

  const [prevCancelToken, setPrevCancelToken] = useState(cancelEditToken)
  if (prevCancelToken !== cancelEditToken) {
    setPrevCancelToken(cancelEditToken)
    if (editingId !== null) {
      setEditingId(null)
      setEditingName("")
    }
  }

  useEffect(() => {
    onEditingChange?.(editingId !== null)
  }, [editingId, onEditingChange])

  useEffect(() => {
    if (!isOpen || !isAuthConfigured) return
    let active = true

    getPasskeyCapabilities()
      .then((caps) => {
        if (!active) return
        setCanCreatePasskey(caps.supported)
      })
      .catch(() => {
        if (!active) return
        setCanCreatePasskey(false)
      })

    getPasskeys({ suppressToast: true })
      .then((data) => {
        if (!active) return
        setPasskeys(data.passkeys)
        setPasskeysEnabled?.(data.passkeys.length > 0)
        const nextMeta = { rpId: data.rp_id, userId: data.user_id }
        setMeta(nextMeta)
        onMetaLoaded?.(nextMeta)
        void signalAllAcceptedCredentials(
          data.rp_id,
          data.user_id,
          data.passkeys.map((item) => item.id)
        )
      })
      .catch((error: unknown) => {
        if (!active) return
        console.error("Failed to fetch passkeys:", error)
      })
      .finally(() => {
        if (active) {
          setIsLoading(false)
        }
      })

    return () => {
      active = false
    }
  }, [isOpen, isAuthConfigured, onMetaLoaded, setPasskeysEnabled])

  const refreshPasskeys = async (syncSignals: boolean) => {
    const data = await getPasskeys({ suppressToast: true })
    setPasskeys(data.passkeys)
    setPasskeysEnabled?.(data.passkeys.length > 0)
    const nextMeta = { rpId: data.rp_id, userId: data.user_id }
    setMeta(nextMeta)
    onMetaLoaded?.(nextMeta)
    if (syncSignals) {
      await signalAllAcceptedCredentials(
        data.rp_id,
        data.user_id,
        data.passkeys.map((item) => item.id)
      )
    }
  }

  const handleRegister = async () => {
    setIsRegistering(true)
    try {
      const { challenge_id: challengeId, options } = await getPasskeyRegistrationOptions()
      const publicKey = await parseCreationOptions(options)
      const rpId = extractRpIdFromCreationOptions(options) ?? meta?.rpId

      let credential: Credential | null
      try {
        credential = await navigator.credentials.create({ publicKey })
      } catch (webauthnErr: unknown) {
        const message = formatWebAuthnClientError(webauthnErr)
        if (message) {
          toast.error(message)
        }
        return
      }

      const encoded = serializeCredential(credential)
      try {
        await verifyPasskeyRegistration(challengeId, encoded, newPasskeyName)
      } catch (verifyErr: unknown) {
        // Only signal unknown credential on explicit HTTP 400 rejection (never on
        // 409 Conflict, 401 session expiry, or transient 5xx/network errors).
        if (getHttpStatus(verifyErr) === 400) {
          await signalUnknownCredential(rpId, encoded.id)
        }
        if (!isToastedError(verifyErr)) {
          toast.error("Failed to verify new passkey.")
        }
        return
      }

      setNewPasskeyName("")
      await refreshPasskeys(false)
      toast.success("Passkey registered successfully!")
    } catch (error: unknown) {
      if (!isToastedError(error)) {
        toast.error("Failed to register passkey.")
      }
    } finally {
      setIsRegistering(false)
    }
  }

  const startRename = (passkey: PasskeySummary) => {
    setEditingId(passkey.id)
    setEditingName(passkey.name)
  }

  const cancelRename = () => {
    setEditingId(null)
    setEditingName("")
  }

  const handleSaveRename = async (credentialId: string) => {
    const trimmed = editingName.trim()
    if (!trimmed) {
      toast.error("Passkey name cannot be empty.")
      return
    }
    setBusyId(credentialId)
    try {
      const updated = await renamePasskey(credentialId, trimmed)
      setPasskeys((prev) =>
        prev.map((item) => (item.id === credentialId ? updated : item))
      )
      setEditingId(null)
      setEditingName("")
      toast.success("Passkey renamed.")
    } catch (error: unknown) {
      if (!isToastedError(error)) {
        toast.error("Failed to rename passkey.")
      }
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (credentialId: string) => {
    setBusyId(credentialId)
    try {
      await deletePasskey(credentialId)
      await refreshPasskeys(true)
      toast.success("Passkey removed.")
    } catch (error: unknown) {
      if (!isToastedError(error)) {
        toast.error("Failed to remove passkey.")
      }
    } finally {
      setBusyId(null)
    }
  }

  const isActionBusy = disabled || isLoading || isRegistering || busyId !== null

  return (
    <div className="space-y-3 pt-2">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div>
          <h4 className="text-sm font-medium">Passkeys</h4>
          <p className="text-xs text-muted-foreground">
            Sign in faster with Touch ID, Face ID, Windows Hello, or a password manager. Your password remains available as a fallback.
          </p>
        </div>
      </div>

      {!isAuthConfigured ? (
        <p className="text-xs text-muted-foreground">
          Save a username and password above before registering passkeys.
        </p>
      ) : (
        <>
          {canCreatePasskey && (
            <div className="flex flex-col sm:flex-row gap-2">
              <div className="flex-1">
                <Label htmlFor="new-passkey-name" className="sr-only">
                  Passkey Label (optional)
                </Label>
                <Input
                  id="new-passkey-name"
                  value={newPasskeyName}
                  onChange={(e) => setNewPasskeyName(e.target.value)}
                  placeholder="Optional label (e.g. MacBook Touch ID)"
                  maxLength={100}
                  disabled={isActionBusy}
                />
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleRegister}
                disabled={isActionBusy}
                className="shrink-0 h-9"
              >
                {isRegistering ? (
                  <>
                    <Loader2 className="w-4 h-4 mr-2 motion-safe:animate-spin" />
                    Registering...
                  </>
                ) : (
                  <>
                    <Plus className="w-4 h-4 mr-2" />
                    Add Passkey
                  </>
                )}
              </Button>
            </div>
          )}

          {isLoading ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="w-3.5 h-3.5 motion-safe:animate-spin" />
              <span>Loading passkeys...</span>
            </div>
          ) : passkeys.length === 0 ? (
            <p className="text-xs text-muted-foreground rounded-md border border-dashed border-border px-3 py-2">
              No passkeys registered yet.
            </p>
          ) : (
            <ul className="space-y-2" aria-label="Registered passkeys">
              {passkeys.map((passkey) => {
                const isEditing = editingId === passkey.id
                const isItemBusy = busyId === passkey.id
                const showProviderBadge =
                  passkey.provider_name && passkey.provider_name !== passkey.name

                return (
                  <li
                    key={passkey.id}
                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 rounded-md border border-border bg-muted/30 px-3 py-2"
                  >
                    <div className="flex items-start gap-2.5 min-w-0 flex-1">
                      <KeyRound className="w-4 h-4 mt-0.5 shrink-0 text-muted-foreground" />
                      <div className="min-w-0 flex-1">
                        {isEditing ? (
                          <div className="flex items-center gap-1.5">
                            <Input
                              aria-label="Edit passkey name"
                              value={editingName}
                              onChange={(e) => setEditingName(e.target.value)}
                              maxLength={100}
                              disabled={isItemBusy}
                              className="h-8 text-sm"
                              onKeyDown={(e) => {
                                if (e.key === "Enter") {
                                  e.preventDefault()
                                  void handleSaveRename(passkey.id)
                                } else if (e.key === "Escape") {
                                  cancelRename()
                                }
                              }}
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              className="h-8 w-8 shrink-0"
                              aria-label="Save passkey name"
                              onClick={() => handleSaveRename(passkey.id)}
                              disabled={isItemBusy}
                            >
                              <Check className="w-4 h-4" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              className="h-8 w-8 shrink-0"
                              aria-label="Cancel renaming passkey"
                              onClick={cancelRename}
                              disabled={isItemBusy}
                            >
                              <X className="w-4 h-4" />
                            </Button>
                          </div>
                        ) : (
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-sm font-medium truncate">
                              {passkey.name}
                            </span>
                            {showProviderBadge && (
                              <Badge variant="secondary" className="text-[11px]">
                                {passkey.provider_name}
                              </Badge>
                            )}
                            {passkey.backed_up && (
                              <Badge variant="outline" className="text-[11px]">
                                Synced
                              </Badge>
                            )}
                          </div>
                        )}
                        <p className="text-xs text-muted-foreground mt-0.5">
                          Added {formatDateTime(passkey.created_at)}
                          {" · "}
                          {passkey.last_used_at
                            ? `Last used ${formatDateTime(passkey.last_used_at)}`
                            : "Never used"}
                        </p>
                      </div>
                    </div>

                    {!isEditing && (
                      <div className="flex items-center gap-1 shrink-0 self-end sm:self-center">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8"
                          aria-label={`Rename ${passkey.name}`}
                          onClick={() => startRename(passkey)}
                          disabled={isActionBusy}
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8 text-destructive hover:text-destructive"
                          aria-label={`Delete ${passkey.name}`}
                          onClick={() => handleDelete(passkey.id)}
                          disabled={isActionBusy}
                        >
                          {isItemBusy ? (
                            <Loader2 className="w-3.5 h-3.5 motion-safe:animate-spin" />
                          ) : (
                            <Trash2 className="w-3.5 h-3.5" />
                          )}
                        </Button>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </>
      )}
    </div>
  )
}
