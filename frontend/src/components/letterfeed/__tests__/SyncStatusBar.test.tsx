import React from "react"
import { render, screen, fireEvent } from "@testing-library/react"
import "@testing-library/jest-dom"
import { SyncStatusBar } from "../SyncStatusBar"
import type { SyncStatus } from "@/lib/api"

const baseStatus: SyncStatus = {
  is_running: false,
  last_run_at: "2026-12-18T14:30:00Z",
  last_success_at: "2026-12-18T14:30:00Z",
  last_status: "idle",
  last_error: null,
  last_emails_processed: 0,
  next_run_at: "2026-12-18T15:00:00Z",
}

describe("SyncStatusBar", () => {
  it("renders nothing when status is null", () => {
    const { container } = render(<SyncStatusBar status={null} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("renders idle state with Never when last_run_at is null", () => {
    render(<SyncStatusBar status={{ ...baseStatus, last_run_at: null, next_run_at: null }} />)
    expect(screen.getByText("Idle")).toBeInTheDocument()
    expect(screen.getByText("Never")).toBeInTheDocument()
    expect(screen.queryByText(/Next check:/)).not.toBeInTheDocument()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /History/i })).not.toBeInTheDocument()
  })

  it("renders running state while syncing", () => {
    render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          is_running: true,
          last_status: "running",
        }}
      />
    )
    expect(screen.getByText("Syncing...")).toBeInTheDocument()
  })

  it("renders success state with processed count and next check", () => {
    render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "success",
          last_emails_processed: 7,
        }}
      />
    )
    expect(screen.getByText("Sync healthy")).toBeInTheDocument()
    expect(screen.getByText("7")).toBeInTheDocument()
    expect(screen.getByText(/Next check:/)).toBeInTheDocument()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })

  it("renders an alert banner when last_status is error with last_error", () => {
    render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "error",
          last_error: "IMAP authentication failed",
        }}
      />
    )
    expect(screen.getByText("Last sync failed")).toBeInTheDocument()
    expect(screen.getByRole("alert")).toHaveTextContent("IMAP authentication failed")
  })

  it("toggles collapsible recent sync run history when recent_runs is non-empty", () => {
    render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "success",
          recent_runs: [
            {
              id: 1,
              started_at: "2026-12-18T14:30:00Z",
              finished_at: "2026-12-18T14:30:05Z",
              status: "success",
              emails_processed: 1,
              error: null,
            },
            {
              id: 2,
              started_at: "2026-12-18T14:00:00Z",
              finished_at: "2026-12-18T14:00:03Z",
              status: "error",
              emails_processed: 0,
              error: "Connection timed out",
            },
          ],
        }}
      />
    )

    const toggleButton = screen.getByRole("button", { name: /History/i })
    expect(toggleButton).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Connection timed out")).not.toBeInTheDocument()

    fireEvent.click(toggleButton)
    expect(toggleButton).toHaveAttribute("aria-expanded", "true")
    expect(screen.getByText("Success")).toBeInTheDocument()
    expect(screen.getByText("5s")).toBeInTheDocument()
    expect(screen.getByText("1 email processed")).toBeInTheDocument()
    expect(screen.getByText("Error")).toBeInTheDocument()
    expect(screen.getByText("3s")).toBeInTheDocument()
    expect(screen.getByText("0 emails processed")).toBeInTheDocument()
    expect(screen.getByText("Connection timed out")).toBeInTheDocument()

    fireEvent.click(toggleButton)
    expect(toggleButton).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Connection timed out")).not.toBeInTheDocument()
  })

  it("renders IMAP IDLE live badge when imap_idle_active is true", () => {
    const { rerender } = render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "success",
          imap_idle_active: true,
        }}
      />
    )
    expect(screen.getByText("IMAP IDLE live")).toBeInTheDocument()

    rerender(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "success",
          imap_idle_active: false,
        }}
      />
    )
    expect(screen.queryByText("IMAP IDLE live")).not.toBeInTheDocument()
  })

  it("renders consecutive failures pill only when consecutive_failures > 1", () => {
    const { rerender } = render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "error",
          consecutive_failures: 1,
        }}
      />
    )
    expect(screen.queryByText(/consecutive failures/i)).not.toBeInTheDocument()

    rerender(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "error",
          consecutive_failures: 4,
        }}
      />
    )
    expect(screen.getByText("4 consecutive failures")).toBeInTheDocument()
  })

  it("formats sub-second and multi-minute durations in history and omits duration when finished_at is null", () => {
    render(
      <SyncStatusBar
        status={{
          ...baseStatus,
          last_status: "success",
          recent_runs: [
            {
              id: 1,
              started_at: "2026-12-18T14:30:00.000Z",
              finished_at: "2026-12-18T14:30:00.420Z",
              status: "success",
              emails_processed: 0,
              error: null,
            },
            {
              id: 2,
              started_at: "2026-12-18T14:00:00Z",
              finished_at: "2026-12-18T14:02:15Z",
              status: "success",
              emails_processed: 2,
              error: null,
            },
            {
              id: 3,
              started_at: "2026-12-18T13:00:00Z",
              finished_at: null,
              status: "error",
              emails_processed: 0,
              error: "Interrupted",
            },
          ],
        }}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /History/i }))
    expect(screen.getByText("420ms")).toBeInTheDocument()
    expect(screen.getByText("2m 15s")).toBeInTheDocument()
    expect(screen.getByText("Interrupted")).toBeInTheDocument()
  })
})
