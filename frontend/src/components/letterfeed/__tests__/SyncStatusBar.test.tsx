import React from "react"
import { render, screen } from "@testing-library/react"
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
})
