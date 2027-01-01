import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import LoginPage from "@/app/login/page"
import { useAuth } from "@/hooks/useAuth"
import { useRouter } from "next/navigation"
import { toast } from "sonner"
import * as api from "@/lib/api"
import * as passkeys from "@/lib/passkeys"

// Mock the necessary hooks and modules
jest.mock("@/hooks/useAuth")
jest.mock("sonner", () => ({
  toast: {
    error: jest.fn(),
  },
}))
jest.mock("next/navigation", () => ({
  useRouter: jest.fn(),
}))
jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getPasskeyLoginOptions: jest.fn(),
}))
jest.mock("@/lib/passkeys", () => ({
  ...jest.requireActual("@/lib/passkeys"),
  getPasskeyCapabilities: jest.fn(),
  parseRequestOptions: jest.fn(),
  serializeCredential: jest.fn(),
  signalUnknownCredential: jest.fn(),
}))

const mockedUseAuth = useAuth as jest.Mock
const mockedToast = toast as jest.Mocked<typeof toast>
const mockedUseRouter = useRouter as jest.Mock
const mockedApi = api as jest.Mocked<typeof api>
const mockedPasskeys = passkeys as jest.Mocked<typeof passkeys>

describe("LoginPage", () => {
  const login = jest.fn()
  const loginWithPasskey = jest.fn()

  beforeEach(() => {
    jest.clearAllMocks()
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: false,
      isAuthenticated: false,
      isLoading: false,
    })
    mockedPasskeys.getPasskeyCapabilities.mockResolvedValue({
      supported: false,
      platformAuthenticator: false,
      conditionalGet: false,
    })
  })

  it("renders the login page with proper autocomplete attributes when not authenticated", () => {
    render(<LoginPage />)
    expect(screen.getByText("LetterFeed")).toBeInTheDocument()
    const usernameInput = screen.getByLabelText("Username")
    const passwordInput = screen.getByLabelText("Password")
    expect(usernameInput).toHaveAttribute("autocomplete", "username webauthn")
    expect(passwordInput).toHaveAttribute("autocomplete", "current-password")
    expect(screen.getByRole("button", { name: "Sign In" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Sign in with Passkey/i })).not.toBeInTheDocument()
  })

  it("shows loading spinner when isLoading is true", () => {
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: false,
      isAuthenticated: false,
      isLoading: true,
    })
    render(<LoginPage />)
    expect(screen.getByTestId("loading-spinner")).toBeInTheDocument()
  })

  it("redirects when authenticated", () => {
    const push = jest.fn()
    mockedUseRouter.mockReturnValue({ push })
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: false,
      isAuthenticated: true,
      isLoading: false,
    })
    render(<LoginPage />)
    expect(push).toHaveBeenCalledWith("/")
  })

  it("allows typing in the username and password fields", () => {
    render(<LoginPage />)
    const usernameInput = screen.getByLabelText("Username")
    const passwordInput = screen.getByLabelText("Password")
    fireEvent.change(usernameInput, { target: { value: "test-user" } })
    fireEvent.change(passwordInput, { target: { value: "test-password" } })
    expect(usernameInput).toHaveValue("test-user")
    expect(passwordInput).toHaveValue("test-password")
  })

  it("calls login on form submission and disables Sign In button while submitting", async () => {
    let resolveLogin!: () => void
    login.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          resolveLogin = resolve
        })
    )

    render(<LoginPage />)
    const usernameInput = screen.getByLabelText("Username")
    const passwordInput = screen.getByLabelText("Password")
    fireEvent.change(usernameInput, { target: { value: "test-user" } })
    fireEvent.change(passwordInput, { target: { value: "test-password" } })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))

    expect(screen.getByRole("button", { name: /Signing In/i })).toBeDisabled()

    resolveLogin()
    await waitFor(() => {
      expect(login).toHaveBeenCalledWith("test-user", "test-password", false)
      expect(screen.getByRole("button", { name: "Sign In" })).toBeEnabled()
    })
  })

  it("passes rememberMe=true when Remember me checkbox is checked", async () => {
    login.mockResolvedValueOnce(undefined)
    render(<LoginPage />)
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "test-user" } })
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "test-password" } })
    const checkbox = screen.getByLabelText("Remember me (7 days)")
    expect(checkbox).not.toBeChecked()
    fireEvent.click(checkbox)
    expect(checkbox).toBeChecked()
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))

    await waitFor(() => {
      expect(login).toHaveBeenCalledWith("test-user", "test-password", true)
    })
  })

  it("does not show an error if login fails, as it is handled by the api layer", async () => {
    login.mockRejectedValue(new Error("Invalid username or password"))
    render(<LoginPage />)
    const usernameInput = screen.getByLabelText("Username")
    const passwordInput = screen.getByLabelText("Password")
    fireEvent.change(usernameInput, { target: { value: "wrong-user" } })
    fireEvent.change(passwordInput, { target: { value: "wrong-password" } })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))
    await waitFor(() => {
      expect(login).toHaveBeenCalled()
      expect(mockedToast.error).not.toHaveBeenCalled()
    })
  })

  it("shows an error if username is not provided", async () => {
    render(<LoginPage />)
    const passwordInput = screen.getByLabelText("Password")
    fireEvent.change(passwordInput, { target: { value: "test-password" } })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))
    await waitFor(() => {
      expect(mockedToast.error).toHaveBeenCalledWith("Please fill in all fields")
    })
  })

  it("shows an error if password is not provided", async () => {
    render(<LoginPage />)
    const usernameInput = screen.getByLabelText("Username")
    fireEvent.change(usernameInput, { target: { value: "test-user" } })
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }))
    await waitFor(() => {
      expect(mockedToast.error).toHaveBeenCalledWith("Please fill in all fields")
    })
  })

  it("signs in with a passkey and honors Remember me when passkeys are enabled", async () => {
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: true,
      isAuthenticated: false,
      isLoading: false,
    })
    mockedPasskeys.getPasskeyCapabilities.mockResolvedValue({
      supported: true,
      platformAuthenticator: true,
      conditionalGet: false,
    })
    mockedApi.getPasskeyLoginOptions.mockResolvedValue({
      challenge_id: "challenge-123",
      options: { challenge: "abc", rpId: "letterfeed.example.com" },
    })
    const parsedOptions = { challenge: new Uint8Array([1, 2, 3]), rpId: "letterfeed.example.com" }
    mockedPasskeys.parseRequestOptions.mockResolvedValue(parsedOptions)
    const fakeCred = { id: "dGVzdC1jcmVkLTE", type: "public-key" } as unknown as Credential
    const encodedCred = { id: "dGVzdC1jcmVkLTE", type: "public-key", response: {} }
    mockedPasskeys.serializeCredential.mockReturnValue(encodedCred)
    loginWithPasskey.mockResolvedValueOnce(undefined)

    const getSpy = jest.fn().mockResolvedValue(fakeCred)
    Object.defineProperty(navigator, "credentials", {
      value: { get: getSpy },
      configurable: true,
    })

    render(<LoginPage />)

    const passkeyButton = await screen.findByRole("button", { name: /Sign in with Passkey/i })
    fireEvent.click(screen.getByLabelText("Remember me (7 days)"))
    fireEvent.click(passkeyButton)

    await waitFor(() => {
      expect(getSpy).toHaveBeenCalledWith({ publicKey: parsedOptions })
      expect(loginWithPasskey).toHaveBeenCalledWith("challenge-123", encodedCred, true)
    })
  })

  it("signals unknown credential on HTTP 404 from passkey login verification", async () => {
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: true,
      isAuthenticated: false,
      isLoading: false,
    })
    mockedPasskeys.getPasskeyCapabilities.mockResolvedValue({
      supported: true,
      platformAuthenticator: true,
      conditionalGet: false,
    })
    mockedApi.getPasskeyLoginOptions.mockResolvedValue({
      challenge_id: "challenge-404",
      options: { challenge: "abc", rpId: "letterfeed.example.com" },
    })
    mockedPasskeys.parseRequestOptions.mockResolvedValue({
      challenge: new Uint8Array([1]),
      rpId: "letterfeed.example.com",
    })
    const fakeCred = { id: "dGVzdC1jcmVkLTQwNA", type: "public-key" } as unknown as Credential
    mockedPasskeys.serializeCredential.mockReturnValue({
      id: "dGVzdC1jcmVkLTQwNA",
      type: "public-key",
    })
    const notFoundErr = Object.assign(new Error("Passkey not recognized."), {
      status: 404,
      toasted: true,
    })
    loginWithPasskey.mockRejectedValueOnce(notFoundErr)

    Object.defineProperty(navigator, "credentials", {
      value: { get: jest.fn().mockResolvedValue(fakeCred) },
      configurable: true,
    })

    render(<LoginPage />)

    const passkeyButton = await screen.findByRole("button", { name: /Sign in with Passkey/i })
    fireEvent.click(passkeyButton)

    await waitFor(() => {
      expect(mockedPasskeys.signalUnknownCredential).toHaveBeenCalledWith(
        "letterfeed.example.com",
        "dGVzdC1jcmVkLTQwNA"
      )
    })
  })

  it("arms Conditional UI autofill and re-arms after a 404 verification failure", async () => {
    mockedUseAuth.mockReturnValue({
      login,
      loginWithPasskey,
      passkeysEnabled: true,
      isAuthenticated: false,
      isLoading: false,
    })
    mockedPasskeys.getPasskeyCapabilities.mockResolvedValue({
      supported: true,
      platformAuthenticator: true,
      conditionalGet: true,
    })
    mockedApi.getPasskeyLoginOptions
      .mockResolvedValueOnce({
        challenge_id: "cond-1",
        options: { challenge: "abc1", rpId: "letterfeed.example.com" },
      })
      .mockResolvedValueOnce({
        challenge_id: "cond-2",
        options: { challenge: "abc2", rpId: "letterfeed.example.com" },
      })
    mockedPasskeys.parseRequestOptions.mockResolvedValue({
      challenge: new Uint8Array([1]),
      rpId: "letterfeed.example.com",
    })
    const fakeCred = { id: "c3RhbGUta2V5", type: "public-key" } as unknown as Credential
    mockedPasskeys.serializeCredential.mockReturnValue({
      id: "c3RhbGUta2V5",
      type: "public-key",
    })
    loginWithPasskey.mockRejectedValueOnce(
      Object.assign(new Error("Passkey not recognized."), { status: 404, toasted: true })
    )

    const getSpy = jest
      .fn()
      .mockResolvedValueOnce(fakeCred)
      .mockImplementationOnce(() => new Promise(() => {}))
    Object.defineProperty(navigator, "credentials", {
      value: { get: getSpy },
      configurable: true,
    })

    render(<LoginPage />)

    await waitFor(() => {
      expect(mockedPasskeys.signalUnknownCredential).toHaveBeenCalledWith(
        "letterfeed.example.com",
        "c3RhbGUta2V5"
      )
      // Re-armed a second conditional request after the 404 failure
      expect(getSpy).toHaveBeenCalledTimes(2)
      expect(getSpy).toHaveBeenNthCalledWith(
        1,
        expect.objectContaining({ mediation: "conditional" })
      )
      expect(getSpy).toHaveBeenNthCalledWith(
        2,
        expect.objectContaining({ mediation: "conditional" })
      )
    })
  })
})
