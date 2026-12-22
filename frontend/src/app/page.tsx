"use client"

import { useState, useEffect, useRef } from "react"
import { toast } from "sonner"

import withAuth from "@/components/withAuth"
import { useAuth } from "@/hooks/useAuth"
import {
  deleteNewsletter,
  getNewsletters,
  getNewsletterJob,
  getSettings,
  getImapFolders,
  getSyncStatus,
  startAsyncReprocess,
  updateNewsletter,
  type DiscoveredSender,
  type Newsletter,
  type NewsletterCreate,
  type NewsletterJobStatus,
  type NewsletterUpdate,
  type Settings as AppSettings,
  type SyncStatus,
} from "@/lib/api"
import { isToastedError } from "@/lib/utils"
import { LoadingSpinner } from "@/components/letterfeed/LoadingSpinner"
import { Header } from "@/components/letterfeed/Header"
import { SyncStatusBar } from "@/components/letterfeed/SyncStatusBar"
import { NewsletterList } from "@/components/letterfeed/NewsletterList"
import { EmptyState } from "@/components/letterfeed/EmptyState"
import { MasterFeedCard } from "@/components/letterfeed/MasterFeedCard"
import { NewsletterDialog } from "@/components/letterfeed/NewsletterDialog"
import { SettingsDialog } from "@/components/letterfeed/SettingsDialog"
import { EntriesDialog } from "@/components/letterfeed/EntriesDialog"
import { DiscoverDialog } from "@/components/letterfeed/DiscoverDialog"
import { EntrySearchDialog } from "@/components/letterfeed/EntrySearchDialog"

const REPROCESS_POLL_INTERVAL_MS = 1500
const MAX_REPROCESS_POLL_ATTEMPTS = 400
const MAX_CONSECUTIVE_POLL_ERRORS = 3

function toNewsletterUpdatePayload(newsletter: Newsletter, isActive: boolean): NewsletterUpdate {
  return {
    name: newsletter.name,
    slug: newsletter.slug,
    is_active: isActive,
    sender_emails: newsletter.senders.map((sender) => sender.email),
    search_folder: newsletter.search_folder ?? null,
    move_to_folder: newsletter.move_to_folder ?? null,
    mark_as_read: newsletter.mark_as_read ?? null,
    keep_in_folder: newsletter.keep_in_folder ?? false,
    extract_content: newsletter.extract_content,
    tags: newsletter.tags ?? [],
    subject_filter: newsletter.subject_filter ?? null,
    list_id_filter: newsletter.list_id_filter ?? null,
    icon_url: newsletter.icon_url ?? null,
    strip_before_text: newsletter.strip_before_text ?? null,
    strip_after_text: newsletter.strip_after_text ?? null,
    subject_strip_prefix: newsletter.subject_strip_prefix ?? null,
  }
}

async function safeFetchSyncStatus(): Promise<SyncStatus | null> {
  if (typeof getSyncStatus !== "function") {
    return null
  }
  try {
    return await getSyncStatus()
  } catch {
    return null
  }
}

async function loadDashboardData() {
  const [newsletters, settings, syncStatus] = await Promise.all([
    getNewsletters(),
    getSettings(),
    safeFetchSyncStatus(),
  ])
  return { newsletters, settings, syncStatus }
}

function LetterFeedApp() {
  const { isAuthEnabled } = useAuth()
  const [newsletters, setNewsletters] = useState<Newsletter[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [settings, setSettings] = useState<AppSettings | null>(null)
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null)
  const [folderOptions, setFolderOptions] = useState<string[]>([])

  const [isAddDialogOpen, setIsAddDialogOpen] = useState(false)
  const [addInitialValues, setAddInitialValues] = useState<Partial<NewsletterCreate> | null>(null)
  const [isDiscoverOpen, setIsDiscoverOpen] = useState(false)
  const [isSearchOpen, setIsSearchOpen] = useState(false)
  const [isSettingsOpen, setIsSettingsOpen] = useState(false)
  const [editingNewsletter, setEditingNewsletter] = useState<Newsletter | null>(null)
  const [entriesNewsletter, setEntriesNewsletter] = useState<Newsletter | null>(null)
  const [reprocessingNewsletterId, setReprocessingNewsletterId] = useState<string | null>(null)

  const foldersLoadedRef = useRef(false)
  const foldersInFlightRef = useRef<Promise<void> | null>(null)
  const reprocessPollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const isMountedRef = useRef(true)

  const fetchData = () =>
    loadDashboardData()
      .then((data) => {
        setNewsletters(data.newsletters)
        setSettings(data.settings)
        setSyncStatus(data.syncStatus)
      })
      .catch((error) => {
        console.error("Failed to fetch data:", error)
      })
      .finally(() => {
        setIsLoading(false)
      })

  const refreshFolders = () => {
    if (foldersInFlightRef.current) {
      return foldersInFlightRef.current
    }
    const request = getImapFolders()
      .then((folders) => {
        setFolderOptions(folders)
        foldersLoadedRef.current = true
      })
      .catch((error) => {
        console.error("Failed to fetch IMAP folders:", error)
      })
      .finally(() => {
        foldersInFlightRef.current = null
      })
    foldersInFlightRef.current = request
    return request
  }

  const ensureFoldersLoaded = () => {
    if (!foldersLoadedRef.current) {
      void refreshFolders()
    }
  }

  useEffect(() => {
    isMountedRef.current = true
    let active = true
    loadDashboardData()
      .then((data) => {
        if (!active) return
        setNewsletters(data.newsletters)
        setSettings(data.settings)
        setSyncStatus(data.syncStatus)
      })
      .catch((error) => {
        console.error("Failed to fetch data:", error)
      })
      .finally(() => {
        if (active) {
          setIsLoading(false)
        }
      })
    return () => {
      active = false
      isMountedRef.current = false
      if (reprocessPollTimeoutRef.current !== null) {
        clearTimeout(reprocessPollTimeoutRef.current)
        reprocessPollTimeoutRef.current = null
      }
    }
  }, [])

  const openAddDialog = () => {
    setAddInitialValues(null)
    setIsAddDialogOpen(true)
    ensureFoldersLoaded()
  }

  const closeAddDialog = (open: boolean) => {
    setIsAddDialogOpen(open)
    if (!open) {
      setAddInitialValues(null)
    }
  }

  const openDiscoverDialog = () => {
    setIsDiscoverOpen(true)
    ensureFoldersLoaded()
  }

  const handleAddDiscoveredCandidate = (
    candidate: DiscoveredSender,
    scannedFolder: string | null
  ) => {
    const searchFolder =
      scannedFolder && settings && scannedFolder !== settings.search_folder
        ? scannedFolder
        : null
    setIsDiscoverOpen(false)
    setAddInitialValues({
      name: candidate.name || candidate.email,
      sender_emails: [candidate.email],
      list_id_filter: candidate.list_id ?? null,
      search_folder: searchFolder,
    })
    setIsAddDialogOpen(true)
    ensureFoldersLoaded()
  }

  const openSettingsDialog = () => {
    setIsSettingsOpen(true)
    ensureFoldersLoaded()
  }

  const openEditDialog = (newsletter: Newsletter) => {
    setEditingNewsletter(newsletter)
    ensureFoldersLoaded()
  }

  const closeEditDialog = (open: boolean) => {
    if (!open) {
      setEditingNewsletter(null)
    }
  }

  const closeEntriesDialog = (open: boolean) => {
    if (!open) {
      setEntriesNewsletter(null)
    }
  }

  const handleToggleActive = async (newsletter: Newsletter) => {
    const nextActive = !newsletter.is_active
    try {
      await updateNewsletter(newsletter.id, toNewsletterUpdatePayload(newsletter, nextActive))
      toast.success(`${nextActive ? "Resumed" : "Paused"} ${newsletter.name}.`)
      void fetchData()
    } catch (error) {
      console.error("Failed to toggle newsletter status:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to update newsletter.")
      }
    }
  }

  const handleBulkToggleActive = async (targets: Newsletter[], active: boolean) => {
    if (targets.length === 0) return
    const results = await Promise.allSettled(
      targets.map((newsletter) =>
        updateNewsletter(newsletter.id, toNewsletterUpdatePayload(newsletter, active), {
          suppressToast: true,
        })
      )
    )
    const succeeded = results.filter((result) => result.status === "fulfilled").length
    const failed = results.length - succeeded
    const actionLabel = active ? "Resumed" : "Paused"
    if (failed === 0) {
      toast.success(
        `${actionLabel} ${succeeded} newsletter${succeeded === 1 ? "" : "s"}.`
      )
    } else if (succeeded > 0) {
      toast.error(
        `${actionLabel} ${succeeded} of ${targets.length} newsletters; ${failed} failed.`
      )
    } else {
      toast.error(
        `Failed to ${active ? "resume" : "pause"} ${failed} newsletter${failed === 1 ? "" : "s"}.`
      )
    }
    await fetchData()
  }

  const handleBulkDelete = async (targets: Newsletter[]) => {
    if (targets.length === 0) return
    const results = await Promise.allSettled(
      targets.map((newsletter) => deleteNewsletter(newsletter.id, { suppressToast: true }))
    )
    const succeeded = results.filter((result) => result.status === "fulfilled").length
    const failed = results.length - succeeded
    if (failed === 0) {
      toast.success(
        `Deleted ${succeeded} newsletter${succeeded === 1 ? "" : "s"}.`
      )
    } else if (succeeded > 0) {
      toast.error(
        `Deleted ${succeeded} of ${targets.length} newsletters; ${failed} failed.`
      )
    } else {
      toast.error(
        `Failed to delete ${failed} newsletter${failed === 1 ? "" : "s"}.`
      )
    }
    await fetchData()
  }

  const clearReprocessPollTimer = () => {
    if (reprocessPollTimeoutRef.current !== null) {
      clearTimeout(reprocessPollTimeoutRef.current)
      reprocessPollTimeoutRef.current = null
    }
  }

  const finishReprocessJob = (newsletter: Newsletter, job: NewsletterJobStatus) => {
    if (!isMountedRef.current) return
    clearReprocessPollTimer()
    setReprocessingNewsletterId(null)
    if (job.status === "failed") {
      toast.error(job.error || "Failed to reprocess feed.")
      return
    }
    toast.success(
      `Reprocessed ${newsletter.name}: ${job.updated} updated, ${job.ingested} added (checked ${job.checked}).`
    )
    void fetchData()
  }

  const pollReprocessJob = (
    newsletter: Newsletter,
    jobId: string,
    attemptsRemaining: number,
    consecutiveErrors: number
  ) => {
    reprocessPollTimeoutRef.current = setTimeout(async () => {
      reprocessPollTimeoutRef.current = null
      if (!isMountedRef.current) return

      try {
        const latest = await getNewsletterJob(jobId)
        if (!isMountedRef.current) return

        if (latest.status !== "running") {
          finishReprocessJob(newsletter, latest)
          return
        }

        if (attemptsRemaining <= 1) {
          setReprocessingNewsletterId(null)
          toast.success(`Reprocessing ${newsletter.name} is still running in the background.`)
          void fetchData()
          return
        }

        pollReprocessJob(newsletter, jobId, attemptsRemaining - 1, 0)
      } catch (error) {
        if (!isMountedRef.current) return
        const nextErrors = consecutiveErrors + 1
        if (isToastedError(error) || nextErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
          setReprocessingNewsletterId(null)
          if (!isToastedError(error)) {
            toast.error(
              error instanceof Error ? error.message : "Failed to reprocess feed."
            )
          }
          return
        }
        pollReprocessJob(newsletter, jobId, attemptsRemaining - 1, nextErrors)
      }
    }, REPROCESS_POLL_INTERVAL_MS)
  }

  const handleReprocessNewsletter = async (newsletter: Newsletter) => {
    if (reprocessingNewsletterId !== null) return
    clearReprocessPollTimer()
    setReprocessingNewsletterId(newsletter.id)
    try {
      const job = await startAsyncReprocess(newsletter.id)
      if (!isMountedRef.current) return

      if (job.status !== "running") {
        finishReprocessJob(newsletter, job)
        return
      }

      pollReprocessJob(newsletter, job.job_id, MAX_REPROCESS_POLL_ATTEMPTS, 0)
    } catch (error) {
      console.error("Failed to reprocess newsletter feed:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to reprocess feed.")
      }
      if (isMountedRef.current) {
        setReprocessingNewsletterId(null)
      }
    }
  }

  if (isLoading) {
    return <LoadingSpinner />
  }

  return (
    <div className="min-h-screen bg-background">
      <div className="container mx-auto px-4 sm:px-6 lg:px-8 py-8">
        <Header
          onOpenAddNewsletter={openAddDialog}
          onOpenDiscover={openDiscoverDialog}
          onOpenSearch={() => setIsSearchOpen(true)}
          onOpenSettings={openSettingsDialog}
          onProcessSuccess={fetchData}
          onSyncStatusChange={setSyncStatus}
        />

        <SyncStatusBar status={syncStatus} />

        {newsletters.length > 0 && (
          <MasterFeedCard
            masterFeedToken={settings?.master_feed_token}
            newsletters={newsletters}
            isAuthEnabled={isAuthEnabled}
            onTokenRotated={fetchData}
          />
        )}

        {newsletters.length > 0 ? (
          <NewsletterList
            newsletters={newsletters}
            onEditNewsletter={openEditDialog}
            onToggleActive={handleToggleActive}
            onViewEntries={setEntriesNewsletter}
            onReprocess={handleReprocessNewsletter}
            onBulkToggleActive={handleBulkToggleActive}
            onBulkDelete={handleBulkDelete}
            reprocessingNewsletterId={reprocessingNewsletterId}
            isAuthEnabled={isAuthEnabled}
            masterFeedToken={settings?.master_feed_token}
          />
        ) : (
          <EmptyState onAddNewsletter={openAddDialog} />
        )}

        <NewsletterDialog
          initialValues={addInitialValues}
          isOpen={isAddDialogOpen}
          folderOptions={folderOptions}
          isAuthEnabled={isAuthEnabled}
          onOpenChange={closeAddDialog}
          onSuccess={fetchData}
        />

        <NewsletterDialog
          newsletter={editingNewsletter}
          isOpen={!!editingNewsletter}
          folderOptions={folderOptions}
          isAuthEnabled={isAuthEnabled}
          onOpenChange={closeEditDialog}
          onSuccess={() => {
            setEditingNewsletter(null)
            fetchData()
          }}
          onBackfillSuccess={fetchData}
          onReprocessSuccess={fetchData}
        />

        <DiscoverDialog
          isOpen={isDiscoverOpen}
          folderOptions={folderOptions}
          defaultFolder={settings?.search_folder}
          onOpenChange={setIsDiscoverOpen}
          onAddCandidate={handleAddDiscoveredCandidate}
        />

        <EntrySearchDialog
          isOpen={isSearchOpen}
          onOpenChange={setIsSearchOpen}
          newsletters={newsletters}
        />

        <EntriesDialog
          newsletter={entriesNewsletter}
          isOpen={!!entriesNewsletter}
          onOpenChange={closeEntriesDialog}
          onEntryDeleted={fetchData}
        />

        {settings && (
          <SettingsDialog
            settings={settings}
            folderOptions={folderOptions}
            isOpen={isSettingsOpen}
            onOpenChange={setIsSettingsOpen}
            onSuccess={() => {
              fetchData()
              foldersLoadedRef.current = false
              void refreshFolders()
            }}
          />
        )}
      </div>
    </div>
  )
}

export default withAuth(LetterFeedApp)
