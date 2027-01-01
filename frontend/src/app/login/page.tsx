"use client"

import type React from "react"
import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import Image from "next/image"
import { KeyRound } from "lucide-react"
import { useAuth } from "@/hooks/useAuth"
import { toast } from "sonner"
import { useRouter } from "next/navigation"
import { LoadingSpinner } from "@/components/letterfeed/LoadingSpinner"
import { getHttpStatus, getPasskeyLoginOptions } from "@/lib/api"
import {
  extractRpIdFromRequestOptions,
  formatWebAuthnClientError,
  getPasskeyCapabilities,
  isWebAuthnCancelOrAbortError,
  parseRequestOptions,
  serializeCredential,
  signalUnknownCredential,
} from "@/lib/passkeys"
import { isToastedError } from "@/lib/utils"

export default function LoginPage() {
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [rememberMe, setRememberMe] = useState(false)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isPasskeyLoading, setIsPasskeyLoading] = useState(false)
  const [passkeySupported, setPasskeySupported] = useState(false)
  const [conditionalGetSupported, setConditionalGetSupported] = useState(false)
  const [conditionalTrigger, setConditionalTrigger] = useState(0)

  const { login, loginWithPasskey, passkeysEnabled, isAuthenticated, isLoading } = useAuth()
  const router = useRouter()

  const conditionalAbortRef = useRef<AbortController | null>(null)
  const rememberMeRef = useRef(rememberMe)
  useEffect(() => {
    rememberMeRef.current = rememberMe
  }, [rememberMe])

  useEffect(() => {
    if (!isLoading && isAuthenticated) {
      router.push("/")
    }
  }, [isLoading, isAuthenticated, router])

  useEffect(() => {
    if (isLoading || isAuthenticated || !passkeysEnabled) {
      return
    }
    let active = true
    getPasskeyCapabilities()
      .then((caps) => {
        if (!active) return
        setPasskeySupported(caps.supported)
        setConditionalGetSupported(caps.conditionalGet)
      })
      .catch(() => {
        if (!active) return
        setPasskeySupported(false)
        setConditionalGetSupported(false)
      })
    return () => {
      active = false
    }
  }, [isLoading, isAuthenticated, passkeysEnabled])

  // Arm Conditional UI autofill when the browser and server both support passkeys.
  // Refresh before the 5-minute server challenge TTL and re-arm after verification failures.
  useEffect(() => {
    if (isLoading || isAuthenticated || !passkeysEnabled || !conditionalGetSupported) {
      return
    }
    const CHALLENGE_REFRESH_MS = 240_000
    let active = true
    let armedAt = 0
    let refreshTimer: number | null = null
    const abortController = new AbortController()
    conditionalAbortRef.current = abortController

    const clearRefreshTimer = () => {
      if (refreshTimer !== null) {
        window.clearTimeout(refreshTimer)
        refreshTimer = null
      }
    }

    const handleVisibilityChange = () => {
      if (
        active &&
        document.visibilityState === "visible" &&
        armedAt > 0 &&
        Date.now() - armedAt >= CHALLENGE_REFRESH_MS
      ) {
        clearRefreshTimer()
        abortController.abort()
        setConditionalTrigger((n) => n + 1)
      }
    }
    document.addEventListener("visibilitychange", handleVisibilityChange)

    const runConditionalAuth = async () => {
      try {
        const { challenge_id: challengeId, options } = await getPasskeyLoginOptions({
          suppressToast: true,
        })
        if (!active || abortController.signal.aborted) return
        const publicKey = await parseRequestOptions(options)
        if (!active || abortController.signal.aborted) return

        armedAt = Date.now()
        refreshTimer = window.setTimeout(() => {
          if (active) {
            abortController.abort()
            setConditionalTrigger((n) => n + 1)
          }
        }, CHALLENGE_REFRESH_MS)

        const credential = await navigator.credentials.get({
          publicKey,
          signal: abortController.signal,
          mediation: "conditional",
        })
        clearRefreshTimer()
        if (!active) return

        setIsPasskeyLoading(true)
        const encoded = serializeCredential(credential)
        const rpId = extractRpIdFromRequestOptions(options)
        try {
          await loginWithPasskey(challengeId, encoded, rememberMeRef.current)
        } catch (verifyErr: unknown) {
          if (getHttpStatus(verifyErr) === 404) {
            await signalUnknownCredential(rpId, encoded.id)
          }
          if (!isToastedError(verifyErr)) {
            toast.error("Passkey sign-in failed.")
          }
          if (active) {
            setConditionalTrigger((n) => n + 1)
          }
        } finally {
          if (active) {
            setIsPasskeyLoading(false)
          }
        }
      } catch (err: unknown) {
        clearRefreshTimer()
        if (!active || isWebAuthnCancelOrAbortError(err)) {
          return
        }
        console.warn("Conditional passkey autofill unavailable:", err)
      }
    }

    runConditionalAuth()

    return () => {
      active = false
      clearRefreshTimer()
      document.removeEventListener("visibilitychange", handleVisibilityChange)
      abortController.abort()
      if (conditionalAbortRef.current === abortController) {
        conditionalAbortRef.current = null
      }
    }
  }, [
    isLoading,
    isAuthenticated,
    passkeysEnabled,
    conditionalGetSupported,
    conditionalTrigger,
    loginWithPasskey,
  ])

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault()

    if (!username || !password) {
      toast.error("Please fill in all fields")
      return
    }

    setIsSubmitting(true)
    try {
      await login(username, password, rememberMe)
    } catch {
      // The error is already toasted by the API layer,
    } finally {
      setIsSubmitting(false)
    }
  }

  const handlePasskeyLogin = async () => {
    conditionalAbortRef.current?.abort()
    conditionalAbortRef.current = null

    setIsPasskeyLoading(true)
    try {
      const { challenge_id: challengeId, options } = await getPasskeyLoginOptions()
      const publicKey = await parseRequestOptions(options)
      const rpId = extractRpIdFromRequestOptions(options)

      let credential: Credential | null
      try {
        credential = await navigator.credentials.get({ publicKey })
      } catch (webauthnErr: unknown) {
        const message = formatWebAuthnClientError(webauthnErr)
        if (message) {
          toast.error(message)
        }
        if (conditionalGetSupported) {
          setConditionalTrigger((n) => n + 1)
        }
        return
      }

      const encoded = serializeCredential(credential)
      try {
        await loginWithPasskey(challengeId, encoded, rememberMe)
      } catch (verifyErr: unknown) {
        if (getHttpStatus(verifyErr) === 404) {
          await signalUnknownCredential(rpId, encoded.id)
        }
        if (!isToastedError(verifyErr)) {
          toast.error("Passkey sign-in failed.")
        }
      }
    } catch (err: unknown) {
      if (!isToastedError(err)) {
        toast.error("Could not start passkey sign-in.")
      }
    } finally {
      setIsPasskeyLoading(false)
    }
  }

  if (isLoading || (!isLoading && isAuthenticated)) {
    return <LoadingSpinner />
  }

  const isBusy = isSubmitting || isPasskeyLoading
  const showPasskeyButton = Boolean(passkeysEnabled && passkeySupported)

  return (
    <div className="min-h-screen bg-background flex items-center justify-center">
      <div className="max-w-md w-full space-y-8 p-8">
        <div className="text-center">
          <div className="flex justify-center mb-4">
            <Image
              src="/logo.png"
              alt="LetterFeed Logo"
              width={48}
              height={48}
              className="rounded-lg"
            />
          </div>
          <h1 className="text-3xl font-bold text-foreground">LetterFeed</h1>
          <p id="signin-description" className="mt-2 text-muted-foreground">
            Sign in to your account
          </p>
        </div>

        <Card>
          <CardContent className="p-6 space-y-4">
            <form onSubmit={handleLogin} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="username">Username</Label>
                <Input
                  id="username"
                  name="username"
                  type="text"
                  autoComplete="username webauthn"
                  autoFocus
                  aria-describedby="signin-description"
                  spellCheck={false}
                  autoCapitalize="none"
                  autoCorrect="off"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="Enter your username"
                  disabled={isBusy}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="password">Password</Label>
                <Input
                  id="password"
                  name="password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter your password"
                  disabled={isBusy}
                />
              </div>
              <div className="flex items-center space-x-2">
                <Checkbox
                  id="remember-me"
                  checked={rememberMe}
                  onCheckedChange={(checked) => setRememberMe(checked === true)}
                  disabled={isBusy}
                />
                <Label htmlFor="remember-me" className="text-sm font-normal">
                  Remember me (7 days)
                </Label>
              </div>

              <Button type="submit" className="w-full" disabled={isBusy}>
                {isSubmitting ? "Signing In..." : "Sign In"}
              </Button>
            </form>

            {showPasskeyButton && (
              <>
                <div className="relative">
                  <div className="absolute inset-0 flex items-center">
                    <span className="w-full border-t border-border" />
                  </div>
                  <div className="relative flex justify-center text-xs uppercase">
                    <span className="bg-card px-2 text-muted-foreground">Or</span>
                  </div>
                </div>

                <Button
                  type="button"
                  variant="outline"
                  className="w-full"
                  onClick={handlePasskeyLogin}
                  disabled={isBusy}
                >
                  <KeyRound className="w-4 h-4 mr-2" />
                  {isPasskeyLoading ? "Waiting for Passkey..." : "Sign in with Passkey"}
                </Button>
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
