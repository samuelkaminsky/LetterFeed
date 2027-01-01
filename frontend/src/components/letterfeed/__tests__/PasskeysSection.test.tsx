import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { PasskeysSection } from "../PasskeysSection"
import * as api from "@/lib/api"
import * as passkeysLib from "@/lib/passkeys"
import { toast } from "sonner"

jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getPasskeys: jest.fn(),
  getPasskeyRegistrationOptions: jest.fn(),
  verifyPasskeyRegistration: jest.fn(),
  renamePasskey: jest.fn(),
  deletePasskey: jest.fn(),
}))

jest.mock("@/lib/passkeys", () => ({
  ...jest.requireActual("@/lib/passkeys"),
  getPasskeyCapabilities: jest.fn(),
  parseCreationOptions: jest.fn(),
  serializeCredential: jest.fn(),
  signalAllAcceptedCredentials: jest.fn(),
  signalUnknownCredential: jest.fn(),
}))

jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

const mockedApi = api as jest.Mocked<typeof api>
const mockedPasskeys = passkeysLib as jest.Mocked<typeof passkeysLib>

const samplePasskey: api.PasskeySummary = {
  id: "dGVzdC1jcmVkLTE",
  name: "MacBook Touch ID",
  provider_name: "iCloud Keychain",
  aaguid: "fbfc3007-154e-4ecc-8c0b-6e020557d7bd",
  device_type: "multiDevice",
  backed_up: true,
  transports: ["internal", "hybrid"],
  created_at: "2027-01-01T10:00:00Z",
  last_used_at: "2027-01-01T12:00:00Z",
}

describe("PasskeysSection", () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockedPasskeys.getPasskeyCapabilities.mockResolvedValue({
      supported: true,
      platformAuthenticator: true,
      conditionalGet: true,
    })
    mockedApi.getPasskeys.mockResolvedValue({
      rp_id: "letterfeed.example.com",
      user_id: "dGVzdC11c2VyLTE",
      username: "admin",
      passkeys: [samplePasskey],
    })
  })

  it("shows a helper message when auth is not configured", () => {
    render(<PasskeysSection isOpen={true} isAuthConfigured={false} />)
    expect(
      screen.getByText(/Save a username and password above before registering passkeys/i)
    ).toBeInTheDocument()
    expect(mockedApi.getPasskeys).not.toHaveBeenCalled()
  })

  it("loads passkeys, renders metadata, and syncs accepted credentials via Signal API", async () => {
    render(<PasskeysSection isOpen={true} isAuthConfigured={true} />)

    expect(await screen.findByText("MacBook Touch ID")).toBeInTheDocument()
    expect(screen.getByText("iCloud Keychain")).toBeInTheDocument()
    expect(screen.getByText("Synced")).toBeInTheDocument()
    expect(mockedPasskeys.signalAllAcceptedCredentials).toHaveBeenCalledWith(
      "letterfeed.example.com",
      "dGVzdC11c2VyLTE",
      ["dGVzdC1jcmVkLTE"]
    )
  })

  it("registers a new passkey and refreshes the list", async () => {
    mockedApi.getPasskeyRegistrationOptions.mockResolvedValue({
      challenge_id: "reg-1",
      options: { rp: { id: "letterfeed.example.com", name: "LetterFeed" }, challenge: "xyz" },
    })
    const parsedOptions = {
      rp: { id: "letterfeed.example.com", name: "LetterFeed" },
      challenge: new Uint8Array([1, 2]),
    } as unknown as PublicKeyCredentialCreationOptions
    mockedPasskeys.parseCreationOptions.mockResolvedValue(parsedOptions)
    const fakeCred = { id: "dGVzdC1jcmVkLTI" } as unknown as Credential
    const encodedCred = { id: "dGVzdC1jcmVkLTI", type: "public-key", response: {} }
    mockedPasskeys.serializeCredential.mockReturnValue(encodedCred)
    mockedApi.verifyPasskeyRegistration.mockResolvedValue({
      ...samplePasskey,
      id: "dGVzdC1jcmVkLTI",
      name: "Work Laptop",
    })

    const createSpy = jest.fn().mockResolvedValue(fakeCred)
    Object.defineProperty(navigator, "credentials", {
      value: { create: createSpy },
      configurable: true,
    })

    render(<PasskeysSection isOpen={true} isAuthConfigured={true} />)
    await screen.findByText("MacBook Touch ID")

    fireEvent.change(screen.getByLabelText(/Passkey Label/i), {
      target: { value: "Work Laptop" },
    })
    fireEvent.click(screen.getByRole("button", { name: /Add Passkey/i }))

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith({ publicKey: parsedOptions })
      expect(mockedApi.verifyPasskeyRegistration).toHaveBeenCalledWith(
        "reg-1",
        encodedCred,
        "Work Laptop"
      )
      expect(toast.success).toHaveBeenCalledWith("Passkey registered successfully!")
    })
  })

  it("signals unknown credential only on HTTP 400 verification failure (not 409 or network errors)", async () => {
    mockedApi.getPasskeyRegistrationOptions.mockResolvedValue({
      challenge_id: "reg-fail",
      options: { rp: { id: "letterfeed.example.com", name: "LetterFeed" }, challenge: "xyz" },
    })
    mockedPasskeys.parseCreationOptions.mockResolvedValue({} as PublicKeyCredentialCreationOptions)
    const fakeCred = { id: "b3JwaGFuLWtleQ" } as unknown as Credential
    mockedPasskeys.serializeCredential.mockReturnValue({ id: "b3JwaGFuLWtleQ" })
    Object.defineProperty(navigator, "credentials", {
      value: { create: jest.fn().mockResolvedValue(fakeCred) },
      configurable: true,
    })

    render(<PasskeysSection isOpen={true} isAuthConfigured={true} />)
    await screen.findByText("MacBook Touch ID")

    // HTTP 400 -> signalUnknownCredential IS called
    mockedApi.verifyPasskeyRegistration.mockRejectedValueOnce(
      Object.assign(new Error("Verification failed"), { status: 400, toasted: true })
    )
    fireEvent.click(screen.getByRole("button", { name: /Add Passkey/i }))
    await waitFor(() => {
      expect(mockedPasskeys.signalUnknownCredential).toHaveBeenCalledWith(
        "letterfeed.example.com",
        "b3JwaGFuLWtleQ"
      )
    })

    mockedPasskeys.signalUnknownCredential.mockClear()

    // HTTP 409 Conflict -> signalUnknownCredential must NOT be called
    mockedApi.verifyPasskeyRegistration.mockRejectedValueOnce(
      Object.assign(new Error("Already registered"), { status: 409, toasted: true })
    )
    fireEvent.click(screen.getByRole("button", { name: /Add Passkey/i }))
    await waitFor(() => {
      expect(mockedApi.verifyPasskeyRegistration).toHaveBeenCalledTimes(2)
    })
    expect(mockedPasskeys.signalUnknownCredential).not.toHaveBeenCalled()

    // Transient network error -> signalUnknownCredential must NOT be called
    mockedApi.verifyPasskeyRegistration.mockRejectedValueOnce(new TypeError("Failed to fetch"))
    fireEvent.click(screen.getByRole("button", { name: /Add Passkey/i }))
    await waitFor(() => {
      expect(mockedApi.verifyPasskeyRegistration).toHaveBeenCalledTimes(3)
    })
    expect(mockedPasskeys.signalUnknownCredential).not.toHaveBeenCalled()
  })

  it("renames, deletes a passkey, and updates AuthContext passkeysEnabled", async () => {
    const { AuthContext } = await import("@/contexts/AuthContext")
    const setPasskeysEnabled = jest.fn()

    mockedApi.renamePasskey.mockResolvedValue({
      ...samplePasskey,
      name: "Personal MacBook",
    })
    mockedApi.deletePasskey.mockResolvedValue({ deleted: true })

    render(
      <AuthContext.Provider
        value={{
          isAuthenticated: true,
          isAuthEnabled: true,
          passkeysEnabled: false,
          setPasskeysEnabled,
          login: jest.fn(),
          loginWithPasskey: jest.fn(),
          logout: jest.fn(),
          isLoading: false,
        }}
      >
        <PasskeysSection isOpen={true} isAuthConfigured={true} />
      </AuthContext.Provider>
    )
    await screen.findByText("MacBook Touch ID")
    expect(setPasskeysEnabled).toHaveBeenCalledWith(true)

    // Rename
    fireEvent.click(screen.getByRole("button", { name: /Rename MacBook Touch ID/i }))
    const editInput = screen.getByLabelText("Edit passkey name")
    fireEvent.change(editInput, { target: { value: "Personal MacBook" } })
    fireEvent.click(screen.getByRole("button", { name: "Save passkey name" }))

    await waitFor(() => {
      expect(mockedApi.renamePasskey).toHaveBeenCalledWith("dGVzdC1jcmVkLTE", "Personal MacBook")
      expect(screen.getByText("Personal MacBook")).toBeInTheDocument()
    })

    // Delete last passkey -> flips AuthContext passkeysEnabled to false
    mockedApi.getPasskeys.mockResolvedValueOnce({
      rp_id: "letterfeed.example.com",
      user_id: "dGVzdC11c2VyLTE",
      username: "admin",
      passkeys: [],
    })
    fireEvent.click(screen.getByRole("button", { name: /Delete Personal MacBook/i }))

    await waitFor(() => {
      expect(mockedApi.deletePasskey).toHaveBeenCalledWith("dGVzdC1jcmVkLTE")
      expect(mockedPasskeys.signalAllAcceptedCredentials).toHaveBeenLastCalledWith(
        "letterfeed.example.com",
        "dGVzdC11c2VyLTE",
        []
      )
      expect(setPasskeysEnabled).toHaveBeenLastCalledWith(false)
      expect(screen.getByText(/No passkeys registered yet/i)).toBeInTheDocument()
    })
  })
})
