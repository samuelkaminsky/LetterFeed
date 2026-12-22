"use client"

import { useEffect, useRef, useState, useSyncExternalStore } from "react"
import { Button } from "@/components/ui/button"
import { getSyncStatus, processEmails, type SyncStatus } from "@/lib/api"
import {
  applyTheme,
  getStoredTheme,
  getThemeServerSnapshot,
  nextTheme,
  setStoredTheme,
  subscribeTheme,
  type ThemePreference,
} from "@/lib/theme"
import { isToastedError } from "@/lib/utils"
import { useAuth } from "@/hooks/useAuth"
import { Compass, LogOut, Mail, Monitor, Moon, Plus, Search, Settings, Sun, Loader2 } from "lucide-react"
import Image from "next/image"
import { toast } from "sonner"

const POLL_INTERVAL_MS = 2000
const MAX_POLL_ATTEMPTS = 15

const THEME_META: Record<
  ThemePreference,
  { label: string; title: string; nextLabel: string }
> = {
  system: { label: "System", title: "Theme: System (click for Light)", nextLabel: "Light" },
  light: { label: "Light", title: "Theme: Light (click for Dark)", nextLabel: "Dark" },
  dark: { label: "Dark", title: "Theme: Dark (click for System)", nextLabel: "System" },
}

interface HeaderProps {
  onOpenAddNewsletter: () => void
  onOpenDiscover?: () => void
  onOpenSearch?: () => void
  onOpenSettings: () => void
  onProcessSuccess?: () => void
  onSyncStatusChange?: (status: SyncStatus) => void
}

async function safeGetSyncStatus(): Promise<SyncStatus | undefined> {
  if (typeof getSyncStatus !== "function") {
    return undefined
  }
  try {
    const result = getSyncStatus()
    if (!result || typeof result.then !== "function") {
      return undefined
    }
    return await result
  } catch {
    return undefined
  }
}

export function Header({
  onOpenAddNewsletter,
  onOpenDiscover,
  onOpenSearch,
  onOpenSettings,
  onProcessSuccess,
  onSyncStatusChange,
}: HeaderProps) {
  const { logout, isAuthEnabled } = useAuth()
  const theme = useSyncExternalStore(subscribeTheme, getStoredTheme, getThemeServerSnapshot)
  const [isProcessing, setIsProcessing] = useState(false)
  const pollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const isMountedRef = useRef(true)

  useEffect(() => {
    applyTheme(theme)
  }, [theme])

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      if (pollTimeoutRef.current !== null) {
        clearTimeout(pollTimeoutRef.current)
        pollTimeoutRef.current = null
      }
    }
  }, [])

  const finishProcessing = (status?: SyncStatus) => {
    if (!isMountedRef.current) return
    if (status) {
      onSyncStatusChange?.(status)
    }
    if (status?.last_status === "error") {
      toast.error(status.last_error || "Email processing failed.")
    } else {
      toast.success("Email processing finished successfully!")
    }
    onProcessSuccess?.()
    setIsProcessing(false)
  }

  const pollUntilDone = (attemptsRemaining: number) => {
    pollTimeoutRef.current = setTimeout(async () => {
      pollTimeoutRef.current = null
      if (!isMountedRef.current) return

      const status = await safeGetSyncStatus()
      if (!isMountedRef.current) return

      if (status) {
        onSyncStatusChange?.(status)
        if (!status.is_running) {
          finishProcessing(status)
          return
        }
      }

      if (attemptsRemaining <= 1) {
        toast.success("Email sync is still running in the background.")
        onProcessSuccess?.()
        setIsProcessing(false)
        return
      }

      pollUntilDone(attemptsRemaining - 1)
    }, POLL_INTERVAL_MS)
  }

  const handleProcessEmails = async () => {
    if (pollTimeoutRef.current !== null) {
      clearTimeout(pollTimeoutRef.current)
      pollTimeoutRef.current = null
    }
    setIsProcessing(true)
    try {
      await processEmails()
      const initialStatus = await safeGetSyncStatus()
      if (!isMountedRef.current) return

      if (initialStatus?.is_running) {
        onSyncStatusChange?.(initialStatus)
        pollUntilDone(MAX_POLL_ATTEMPTS)
        return
      }

      finishProcessing(initialStatus)
    } catch (error) {
      console.error(error)
      if (!isToastedError(error)) {
        const message =
          error instanceof Error
            ? error.message
            : "An unexpected error occurred."
        toast.error(message)
      }
      if (isMountedRef.current) {
        setIsProcessing(false)
      }
    }
  }

  const handleCycleTheme = () => {
    setStoredTheme(nextTheme(theme))
  }

  const themeMeta = THEME_META[theme]
  const ThemeIcon = theme === "light" ? Sun : theme === "dark" ? Moon : Monitor

  return (
    <header className="flex flex-col md:flex-row items-center justify-between mb-8">
      <div className="flex items-center gap-4 mb-4 md:mb-0">
        <Image
          src="/logo.png"
          alt="LetterFeed Logo"
          width={48}
          height={48}
          className="rounded-lg"
        />
        <div>
          <h1 className="text-2xl md:text-3xl font-bold text-foreground">LetterFeed</h1>
          <p className="text-muted-foreground mt-1 hidden md:block">
            Newsletters as RSS feeds
          </p>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        <Button onClick={onOpenAddNewsletter} disabled={isProcessing}>
          <Plus className="w-4 h-4 mr-2" />
          Add Newsletter
        </Button>

        {onOpenDiscover && (
          <Button variant="outline" onClick={onOpenDiscover} disabled={isProcessing}>
            <Compass className="w-4 h-4 mr-2" />
            Discover
          </Button>
        )}

        {onOpenSearch && (
          <Button variant="outline" onClick={onOpenSearch}>
            <Search className="w-4 h-4 mr-2" />
            Search Entries
          </Button>
        )}

        <Button variant="outline" onClick={handleProcessEmails} disabled={isProcessing}>
          {isProcessing ? (
            <Loader2 className="w-4 h-4 mr-2 motion-safe:animate-spin" />
          ) : (
            <Mail className="w-4 h-4 mr-2" />
          )}
          {isProcessing ? "Processing..." : "Process Now"}
        </Button>

        <Button variant="outline" onClick={onOpenSettings} disabled={isProcessing}>
          <Settings className="w-4 h-4 mr-2" />
          Settings
        </Button>

        <Button
          type="button"
          variant="outline"
          size="icon"
          onClick={handleCycleTheme}
          title={themeMeta.title}
          aria-label={`Theme: ${themeMeta.label} (switch to ${themeMeta.nextLabel})`}
        >
          <ThemeIcon className="w-4 h-4" />
        </Button>

        {isAuthEnabled && (
          <Button variant="outline" onClick={logout}>
            <LogOut className="w-4 h-4 mr-2" />
            Logout
          </Button>
        )}
      </div>
    </header>
  )
}
