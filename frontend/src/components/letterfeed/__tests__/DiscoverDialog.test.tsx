import React from "react"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { DiscoverDialog } from "../DiscoverDialog"
import * as api from "@/lib/api"

jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  discoverInboxSenders: jest.fn(),
}))

const mockedApi = api as jest.Mocked<typeof api>

describe("DiscoverDialog", () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it("scans inbox with default lookback/folder, displays candidate details and badge, and adds candidate", async () => {
    const onAddCandidate = jest.fn()
    const candidates: api.DiscoveredSender[] = [
      {
        email: "news@tech.example.com",
        name: "Tech Weekly",
        count: 4,
        latest_subject: "Issue #42",
        latest_date: "2026-12-18T12:00:00Z",
        list_id: "tech.example.com",
        has_unsubscribe: true,
      },
      {
        email: "friend@example.com",
        name: "Alex",
        count: 1,
        latest_subject: "Coffee?",
        latest_date: null,
        list_id: null,
        has_unsubscribe: false,
      },
    ]
    mockedApi.discoverInboxSenders.mockResolvedValueOnce({
      folder: "INBOX",
      scanned_messages: 25,
      candidates,
    })

    render(
      <DiscoverDialog
        isOpen={true}
        folderOptions={["INBOX", "Newsletters"]}
        defaultFolder="INBOX"
        onOpenChange={jest.fn()}
        onAddCandidate={onAddCandidate}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Scan Inbox/i }))

    await waitFor(() => {
      expect(mockedApi.discoverInboxSenders).toHaveBeenCalledWith({
        days: 30,
        folder: null,
        limit: 50,
      })
      expect(screen.getByText("Tech Weekly")).toBeInTheDocument()
      expect(screen.getByText("Alex")).toBeInTheDocument()
    })

    expect(screen.getByText(/Scanned 25 messages in/i)).toBeInTheDocument()
    expect(screen.getByText("news@tech.example.com")).toBeInTheDocument()
    expect(screen.getByText("4 emails")).toBeInTheDocument()
    expect(screen.getByText(/Issue #42/)).toBeInTheDocument()
    expect(screen.getByText("List-ID: tech.example.com")).toBeInTheDocument()
    expect(screen.getAllByText("Newsletter")).toHaveLength(1)

    const addButtons = screen.getAllByRole("button", { name: /^Add$/i })
    fireEvent.click(addButtons[0])
    expect(onAddCandidate).toHaveBeenCalledWith(candidates[0], "INBOX")
  })

  it("shows empty state when no candidates are returned", async () => {
    mockedApi.discoverInboxSenders.mockResolvedValueOnce({
      folder: "Newsletters",
      scanned_messages: 10,
      candidates: [],
    })

    render(
      <DiscoverDialog
        isOpen={true}
        folderOptions={["INBOX", "Newsletters"]}
        onOpenChange={jest.fn()}
        onAddCandidate={jest.fn()}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Scan Inbox/i }))

    await waitFor(() => {
      expect(
        screen.getByText("No new newsletter candidates found for this period.")
      ).toBeInTheDocument()
    })
  })

  it("ignores stale scan responses after closing and reopening the dialog", async () => {
    let resolveStale!: (value: api.DiscoverSendersResponse) => void
    mockedApi.discoverInboxSenders.mockImplementationOnce(
      () =>
        new Promise<api.DiscoverSendersResponse>((resolve) => {
          resolveStale = resolve
        })
    )

    const { rerender } = render(
      <DiscoverDialog
        isOpen={true}
        folderOptions={["INBOX"]}
        onOpenChange={jest.fn()}
        onAddCandidate={jest.fn()}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Scan Inbox/i }))
    expect(mockedApi.discoverInboxSenders).toHaveBeenCalledTimes(1)

    rerender(
      <DiscoverDialog
        isOpen={false}
        folderOptions={["INBOX"]}
        onOpenChange={jest.fn()}
        onAddCandidate={jest.fn()}
      />
    )
    rerender(
      <DiscoverDialog
        isOpen={true}
        folderOptions={["INBOX"]}
        onOpenChange={jest.fn()}
        onAddCandidate={jest.fn()}
      />
    )

    resolveStale({
      folder: "INBOX",
      scanned_messages: 99,
      candidates: [
        {
          email: "stale@example.com",
          name: "Stale Sender",
          count: 5,
          latest_subject: "Stale",
          latest_date: null,
          list_id: null,
          has_unsubscribe: true,
        },
      ],
    })

    await Promise.resolve()
    await Promise.resolve()

    expect(screen.queryByText("Stale Sender")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: /Scan Inbox/i })).toBeEnabled()
  })
})
