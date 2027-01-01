import {
  extractRpIdFromCreationOptions,
  extractRpIdFromRequestOptions,
  formatWebAuthnClientError,
  getPasskeyCapabilities,
  isValidBase64Url,
  isWebAuthnCancelOrAbortError,
  parseCreationOptions,
  parseRequestOptions,
  serializeCredential,
  signalAllAcceptedCredentials,
  signalCurrentUserDetails,
  signalUnknownCredential,
} from "../passkeys"

describe("passkeys client helpers", () => {
  const originalPublicKeyCredential = window.PublicKeyCredential
  const originalCredentials = navigator.credentials

  afterEach(() => {
    Object.defineProperty(window, "PublicKeyCredential", {
      value: originalPublicKeyCredential,
      configurable: true,
      writable: true,
    })
    Object.defineProperty(navigator, "credentials", {
      value: originalCredentials,
      configurable: true,
      writable: true,
    })
    jest.restoreAllMocks()
  })

  it("validates strict unpadded Base64URL strings", () => {
    expect(isValidBase64Url("dGVzdC1jcmVkLTE")).toBe(true)
    expect(isValidBase64Url("abc_123-XYZ")).toBe(true)
    expect(isValidBase64Url("")).toBe(false)
    expect(isValidBase64Url("a")).toBe(false) // length % 4 === 1
    expect(isValidBase64Url("dGVzdA==")).toBe(false) // padded
    expect(isValidBase64Url("cred:01")).toBe(false) // invalid char
    expect(isValidBase64Url(123)).toBe(false)
  })

  it("detects capabilities via getClientCapabilities when available", async () => {
    const mockCtor = {
      getClientCapabilities: jest.fn().mockResolvedValue({
        passkeyPlatformAuthenticator: true,
        conditionalGet: true,
      }),
      parseCreationOptionsFromJSON: jest.fn(),
      parseRequestOptionsFromJSON: jest.fn(),
    }
    Object.defineProperty(window, "PublicKeyCredential", {
      value: mockCtor,
      configurable: true,
    })
    Object.defineProperty(navigator, "credentials", {
      value: { get: jest.fn(), create: jest.fn() },
      configurable: true,
    })

    await expect(getPasskeyCapabilities()).resolves.toEqual({
      supported: true,
      platformAuthenticator: true,
      conditionalGet: true,
    })
  })

  it("returns unsupported when PublicKeyCredential is missing", async () => {
    Object.defineProperty(window, "PublicKeyCredential", {
      value: undefined,
      configurable: true,
    })

    await expect(getPasskeyCapabilities()).resolves.toEqual({
      supported: false,
      platformAuthenticator: false,
      conditionalGet: false,
    })
  })

  it("parses creation/request options and serializes credentials via native APIs", async () => {
    const parsedCreate = { rp: { id: "example.com", name: "App" } }
    const parsedGet = { rpId: "example.com" }
    const mockCtor = {
      getClientCapabilities: jest.fn(),
      parseCreationOptionsFromJSON: jest.fn().mockReturnValue(parsedCreate),
      parseRequestOptionsFromJSON: jest.fn().mockReturnValue(parsedGet),
    }
    Object.defineProperty(window, "PublicKeyCredential", {
      value: mockCtor,
      configurable: true,
    })

    await expect(parseCreationOptions({ rp: { id: "example.com" } })).resolves.toBe(
      parsedCreate
    )
    await expect(parseRequestOptions({ rpId: "example.com" })).resolves.toBe(parsedGet)
    expect(extractRpIdFromCreationOptions({ rp: { id: "example.com" } })).toBe("example.com")
    expect(extractRpIdFromRequestOptions({ rpId: "example.com" })).toBe("example.com")

    const fakeCred = {
      toJSON: () => ({ id: "dGVzdC1jcmVkLTE", type: "public-key" }),
    } as unknown as Credential
    expect(serializeCredential(fakeCred)).toEqual({
      id: "dGVzdC1jcmVkLTE",
      type: "public-key",
    })
    expect(() => serializeCredential(null)).toThrow()
  })

  it("gates Signal API calls on valid Base64URL and logs warnings on failure", async () => {
    const warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {})
    const signalUnknown = jest.fn().mockResolvedValue(undefined)
    const signalAccepted = jest.fn().mockRejectedValue(new Error("sync failed"))
    const signalUser = jest.fn().mockResolvedValue(undefined)
    Object.defineProperty(window, "PublicKeyCredential", {
      value: {
        signalUnknownCredential: signalUnknown,
        signalAllAcceptedCredentials: signalAccepted,
        signalCurrentUserDetails: signalUser,
      },
      configurable: true,
    })

    // Invalid Base64URL is skipped safely
    await signalUnknownCredential("example.com", "invalid==id")
    expect(signalUnknown).not.toHaveBeenCalled()

    await signalUnknownCredential("example.com", "dGVzdC1jcmVkLTE")
    expect(signalUnknown).toHaveBeenCalledWith({
      rpId: "example.com",
      credentialId: "dGVzdC1jcmVkLTE",
    })

    // Rejection is non-fatal and logged via console.warn
    await signalAllAcceptedCredentials("example.com", "dGVzdC11c2VyLTE", ["dGVzdC1jcmVkLTE"])
    expect(signalAccepted).toHaveBeenCalledWith({
      rpId: "example.com",
      userId: "dGVzdC11c2VyLTE",
      allAcceptedCredentialIds: ["dGVzdC1jcmVkLTE"],
    })
    expect(warnSpy).toHaveBeenCalled()

    await signalCurrentUserDetails("example.com", "dGVzdC11c2VyLTE", "admin")
    expect(signalUser).toHaveBeenCalledWith({
      rpId: "example.com",
      userId: "dGVzdC11c2VyLTE",
      name: "admin",
      displayName: "admin",
    })
  })

  it("maps WebAuthn DOMException names cleanly", () => {
    expect(isWebAuthnCancelOrAbortError({ name: "NotAllowedError" })).toBe(true)
    expect(isWebAuthnCancelOrAbortError({ name: "AbortError" })).toBe(true)
    expect(formatWebAuthnClientError({ name: "NotAllowedError" })).toBeNull()
    expect(formatWebAuthnClientError({ name: "InvalidStateError" })).toMatch(
      /already registered/i
    )
    expect(formatWebAuthnClientError({ name: "SecurityError" })).toMatch(/HTTPS/i)
  })
})
