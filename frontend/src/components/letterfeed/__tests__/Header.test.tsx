import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import { Header } from "../Header"
import { Toaster } from "@/components/ui/sonner"
import { toast } from "sonner"
import * as api from "@/lib/api"
import { useAuth } from "@/hooks/useAuth"

jest.mock("@/lib/api")
jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: jest.fn(),
  }),
}))
jest.mock("@/hooks/useAuth")

const mockedApi = api as jest.Mocked<typeof api>
const mockedUseAuth = useAuth as jest.Mock

// Mock the toast functions
jest.mock("sonner", () => {
  const original = jest.requireActual("sonner")
  return {
    ...original,
    toast: {
      success: jest.fn(),
      error: jest.fn(),
    },
  }
})

describe("Header", () => {
  const onOpenAddNewsletter = jest.fn()
  const onOpenSettings = jest.fn()
  const onProcessSuccess = jest.fn()
  const logout = jest.fn()
  const consoleError = jest.spyOn(console, "error").mockImplementation(() => {})

  beforeEach(() => {
    jest.clearAllMocks()
    consoleError.mockClear()
    window.localStorage.clear()
    document.documentElement.classList.remove("light", "dark")
    mockedUseAuth.mockReturnValue({
      logout,
      isAuthEnabled: true,
    })
  })

  afterAll(() => {
    consoleError.mockRestore()
  })

  it("renders the header with title and buttons including logout", () => {
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )
    expect(screen.getByText("LetterFeed")).toBeInTheDocument()
    expect(screen.getByText("Add Newsletter")).toBeInTheDocument()
    expect(screen.getByText("Settings")).toBeInTheDocument()
    expect(screen.getByText("Process Now")).toBeInTheDocument()
    expect(screen.getByText("Logout")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /Theme: System/i })).toBeInTheDocument()
  })

  it("renders Discover button when onOpenDiscover is provided and calls it on click", () => {
    const onOpenDiscover = jest.fn()
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenDiscover={onOpenDiscover}
        onOpenSettings={onOpenSettings}
      />
    )
    fireEvent.click(screen.getByRole("button", { name: /Discover/i }))
    expect(onOpenDiscover).toHaveBeenCalledTimes(1)
  })

  it("renders Search Entries button when onOpenSearch is provided and calls it on click", () => {
    const onOpenSearch = jest.fn()
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSearch={onOpenSearch}
        onOpenSettings={onOpenSettings}
      />
    )
    fireEvent.click(screen.getByRole("button", { name: /Search Entries/i }))
    expect(onOpenSearch).toHaveBeenCalledTimes(1)
  })

  it("cycles theme preference system -> light -> dark -> system and updates root classes", () => {
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Theme: System/i }))
    expect(document.documentElement.classList.contains("light")).toBe(true)
    expect(window.localStorage.getItem("letterfeed-theme")).toBe("light")

    fireEvent.click(screen.getByRole("button", { name: /Theme: Light/i }))
    expect(document.documentElement.classList.contains("dark")).toBe(true)
    expect(document.documentElement.classList.contains("light")).toBe(false)
    expect(window.localStorage.getItem("letterfeed-theme")).toBe("dark")

    fireEvent.click(screen.getByRole("button", { name: /Theme: Dark/i }))
    expect(document.documentElement.classList.contains("dark")).toBe(false)
    expect(document.documentElement.classList.contains("light")).toBe(false)
    expect(window.localStorage.getItem("letterfeed-theme")).toBeNull()
  })

  it("does not render the logout button if auth is disabled", () => {
    mockedUseAuth.mockReturnValue({
      logout,
      isAuthEnabled: false,
    })
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )
    expect(screen.queryByText("Logout")).not.toBeInTheDocument()
  })

  it('calls onOpenAddNewsletter when "Add Newsletter" button is clicked', () => {
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )
    fireEvent.click(screen.getByText("Add Newsletter"))
    expect(onOpenAddNewsletter).toHaveBeenCalledTimes(1)
  })

  it('calls onOpenSettings when "Settings" button is clicked', () => {
    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )
    fireEvent.click(screen.getByText("Settings"))
    expect(onOpenSettings).toHaveBeenCalledTimes(1)
  })

  it('calls the process emails API when "Process Now" button is clicked, shows success toast, and invokes onProcessSuccess', async () => {
    mockedApi.processEmails.mockResolvedValue({ message: "Success" })

    render(
      <>
        <Header
          onOpenAddNewsletter={onOpenAddNewsletter}
          onOpenSettings={onOpenSettings}
          onProcessSuccess={onProcessSuccess}
        />
        <Toaster />
      </>
    )

    fireEvent.click(screen.getByText("Process Now"))

    await waitFor(() => {
      expect(api.processEmails).toHaveBeenCalledTimes(1)
    })

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith(
        "Email processing finished successfully!"
      )
      expect(onProcessSuccess).toHaveBeenCalledTimes(1)
    })
  })

  it("shows an error toast if the process emails API call fails with an untoasted error", async () => {
    mockedApi.processEmails.mockRejectedValue(new Error("Failed to process"))

    render(
      <>
        <Header
          onOpenAddNewsletter={onOpenAddNewsletter}
          onOpenSettings={onOpenSettings}
        />
        <Toaster />
      </>
    )

    fireEvent.click(screen.getByText("Process Now"))

    await waitFor(() => {
      expect(api.processEmails).toHaveBeenCalledTimes(1)
    })

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to process")
    })
  })

  it("does not emit a duplicate toast if the error was already toasted by the API layer", async () => {
    const toastedError = Object.assign(new Error("Already toasted"), { toasted: true })
    mockedApi.processEmails.mockRejectedValue(toastedError)

    render(
      <Header
        onOpenAddNewsletter={onOpenAddNewsletter}
        onOpenSettings={onOpenSettings}
      />
    )

    fireEvent.click(screen.getByText("Process Now"))

    await waitFor(() => {
      expect(api.processEmails).toHaveBeenCalledTimes(1)
    })
    await waitFor(() => {
      expect(screen.getByText("Process Now")).toBeEnabled()
    })
    expect(toast.error).not.toHaveBeenCalled()
  })

  it("polls getSyncStatus every 2s while background sync is running and notifies on completion", async () => {
    jest.useFakeTimers()
    const onSyncStatusChange = jest.fn()
    const runningStatus: api.SyncStatus = {
      is_running: true,
      last_run_at: "2026-12-18T12:00:00Z",
      last_success_at: null,
      last_status: "running",
      last_error: null,
      last_emails_processed: 0,
      next_run_at: null,
    }
    const doneStatus: api.SyncStatus = {
      ...runningStatus,
      is_running: false,
      last_status: "success",
      last_success_at: "2026-12-18T12:00:04Z",
      last_emails_processed: 3,
    }

    mockedApi.processEmails.mockResolvedValueOnce({ message: "Started", status: "running" })
    mockedApi.getSyncStatus
      .mockResolvedValueOnce(runningStatus)
      .mockResolvedValueOnce(runningStatus)
      .mockResolvedValueOnce(doneStatus)

    try {
      render(
        <Header
          onOpenAddNewsletter={onOpenAddNewsletter}
          onOpenSettings={onOpenSettings}
          onProcessSuccess={onProcessSuccess}
          onSyncStatusChange={onSyncStatusChange}
        />
      )

      fireEvent.click(screen.getByText("Process Now"))

      await waitFor(() => {
        expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(1)
      })
      expect(onProcessSuccess).not.toHaveBeenCalled()
      expect(onSyncStatusChange).toHaveBeenCalledWith(runningStatus)

      jest.advanceTimersByTime(2000)
      await waitFor(() => {
        expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(2)
      })
      expect(onProcessSuccess).not.toHaveBeenCalled()

      jest.advanceTimersByTime(2000)
      await waitFor(() => {
        expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(3)
        expect(onProcessSuccess).toHaveBeenCalledTimes(1)
        expect(toast.success).toHaveBeenCalledWith(
          "Email processing finished successfully!"
        )
        expect(onSyncStatusChange).toHaveBeenLastCalledWith(doneStatus)
      })
    } finally {
      jest.useRealTimers()
    }
  })

  it("stops polling if unmounted while sync is still running", async () => {
    jest.useFakeTimers()
    const runningStatus: api.SyncStatus = {
      is_running: true,
      last_run_at: "2026-12-18T12:00:00Z",
      last_success_at: null,
      last_status: "running",
      last_error: null,
      last_emails_processed: 0,
      next_run_at: null,
    }

    mockedApi.processEmails.mockResolvedValueOnce({ message: "Started", status: "running" })
    mockedApi.getSyncStatus.mockResolvedValue(runningStatus)

    try {
      const { unmount } = render(
        <Header
          onOpenAddNewsletter={onOpenAddNewsletter}
          onOpenSettings={onOpenSettings}
          onProcessSuccess={onProcessSuccess}
        />
      )

      fireEvent.click(screen.getByText("Process Now"))
      await waitFor(() => {
        expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(1)
      })

      unmount()
      jest.advanceTimersByTime(6000)
      expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(1)
      expect(onProcessSuccess).not.toHaveBeenCalled()
    } finally {
      jest.useRealTimers()
    }
  })
})
