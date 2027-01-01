/** Client-side WebAuthn / Passkey browser helpers using native APIs + polyfill fallback. */

export interface PasskeyCapabilities {
  supported: boolean;
  platformAuthenticator: boolean;
  conditionalGet: boolean;
}

interface SignalUnknownCredentialOptions {
  rpId: string;
  credentialId: string;
}

interface SignalAllAcceptedCredentialsOptions {
  rpId: string;
  userId: string;
  allAcceptedCredentialIds: string[];
}

interface SignalCurrentUserDetailsOptions {
  rpId: string;
  userId: string;
  name: string;
  displayName: string;
}

interface ExtendedPublicKeyCredentialConstructor {
  getClientCapabilities?: () => Promise<Record<string, boolean | undefined>>;
  parseCreationOptionsFromJSON?: (
    options: Record<string, unknown>
  ) => PublicKeyCredentialCreationOptions;
  parseRequestOptionsFromJSON?: (
    options: Record<string, unknown>
  ) => PublicKeyCredentialRequestOptions;
  isUserVerifyingPlatformAuthenticatorAvailable?: () => Promise<boolean>;
  isConditionalMediationAvailable?: () => Promise<boolean>;
  signalUnknownCredential?: (options: SignalUnknownCredentialOptions) => Promise<void>;
  signalAllAcceptedCredentials?: (
    options: SignalAllAcceptedCredentialsOptions
  ) => Promise<void>;
  signalCurrentUserDetails?: (
    options: SignalCurrentUserDetailsOptions
  ) => Promise<void>;
}

let polyfillPromise: Promise<void> | null = null;

/** Lazily load webauthn-polyfills once on the client for Baseline Newly Available APIs. */
export async function ensureWebAuthnPolyfills(): Promise<void> {
  if (typeof window === "undefined" || typeof window.PublicKeyCredential === "undefined") {
    return;
  }
  const ctor = window.PublicKeyCredential as unknown as ExtendedPublicKeyCredentialConstructor;
  if (
    typeof ctor.getClientCapabilities === "function" &&
    typeof ctor.parseCreationOptionsFromJSON === "function" &&
    typeof ctor.parseRequestOptionsFromJSON === "function"
  ) {
    return;
  }
  if (!polyfillPromise) {
    polyfillPromise = import("webauthn-polyfills")
      .then(() => undefined)
      .catch((err: unknown) => {
        console.warn("Failed to load webauthn-polyfills:", err);
      });
  }
  await polyfillPromise;
}

/** Validate an unpadded Base64URL string as required by WebAuthn Signal APIs. */
export function isValidBase64Url(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length % 4 !== 1 &&
    /^[A-Za-z0-9_-]+$/.test(value)
  );
}

function getPublicKeyCredentialCtor(): ExtendedPublicKeyCredentialConstructor | null {
  if (typeof window === "undefined" || typeof window.PublicKeyCredential === "undefined") {
    return null;
  }
  return window.PublicKeyCredential as unknown as ExtendedPublicKeyCredentialConstructor;
}

/** Feature-detect WebAuthn passkey and conditional autofill capabilities. */
export async function getPasskeyCapabilities(): Promise<PasskeyCapabilities> {
  if (
    typeof window === "undefined" ||
    typeof navigator === "undefined" ||
    !navigator.credentials ||
    typeof window.PublicKeyCredential === "undefined"
  ) {
    return { supported: false, platformAuthenticator: false, conditionalGet: false };
  }

  await ensureWebAuthnPolyfills();
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor) {
    return { supported: false, platformAuthenticator: false, conditionalGet: false };
  }

  if (typeof ctor.getClientCapabilities === "function") {
    try {
      const capabilities = await ctor.getClientCapabilities();
      return {
        supported: true,
        platformAuthenticator: Boolean(capabilities.passkeyPlatformAuthenticator),
        conditionalGet: Boolean(capabilities.conditionalGet),
      };
    } catch {
      // Fall through to legacy feature detection
    }
  }

  let platformAuthenticator = false;
  let conditionalGet = false;
  if (typeof ctor.isUserVerifyingPlatformAuthenticatorAvailable === "function") {
    try {
      platformAuthenticator = await ctor.isUserVerifyingPlatformAuthenticatorAvailable();
    } catch {
      platformAuthenticator = false;
    }
  }
  if (typeof ctor.isConditionalMediationAvailable === "function") {
    try {
      conditionalGet = await ctor.isConditionalMediationAvailable();
    } catch {
      conditionalGet = false;
    }
  }

  return { supported: true, platformAuthenticator, conditionalGet };
}

/** Parse server-provided WebAuthn registration options JSON into native browser options. */
export async function parseCreationOptions(
  options: Record<string, unknown>
): Promise<PublicKeyCredentialCreationOptions> {
  await ensureWebAuthnPolyfills();
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor || typeof ctor.parseCreationOptionsFromJSON !== "function") {
    throw new Error("Passkeys are not supported in this browser.");
  }
  return ctor.parseCreationOptionsFromJSON(options);
}

/** Parse server-provided WebAuthn authentication options JSON into native browser options. */
export async function parseRequestOptions(
  options: Record<string, unknown>
): Promise<PublicKeyCredentialRequestOptions> {
  await ensureWebAuthnPolyfills();
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor || typeof ctor.parseRequestOptionsFromJSON !== "function") {
    throw new Error("Passkeys are not supported in this browser.");
  }
  return ctor.parseRequestOptionsFromJSON(options);
}

/** Serialize a WebAuthn PublicKeyCredential using native `.toJSON()`. */
export function serializeCredential(credential: Credential | null): Record<string, unknown> {
  if (!credential) {
    throw new Error("No passkey credential was returned by the browser.");
  }
  const maybeSerializable = credential as unknown as { toJSON?: () => unknown };
  if (typeof maybeSerializable.toJSON !== "function") {
    throw new Error("Passkey serialization is not supported in this browser.");
  }
  const serialized = maybeSerializable.toJSON();
  if (!serialized || typeof serialized !== "object" || Array.isArray(serialized)) {
    throw new Error("Invalid passkey credential serialization.");
  }
  return serialized as Record<string, unknown>;
}

/** Extract the server-provided rp.id from registration options JSON. */
export function extractRpIdFromCreationOptions(
  options: Record<string, unknown>
): string | undefined {
  const rp = options.rp;
  if (rp && typeof rp === "object" && "id" in rp && typeof rp.id === "string") {
    return rp.id;
  }
  return undefined;
}

/** Extract the server-provided rpId from request options JSON. */
export function extractRpIdFromRequestOptions(
  options: Record<string, unknown>
): string | undefined {
  return typeof options.rpId === "string" ? options.rpId : undefined;
}

/** Inform the passkey provider that a credential is unknown to the server. */
export async function signalUnknownCredential(
  rpId: string | undefined,
  credentialId: unknown
): Promise<void> {
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor || typeof ctor.signalUnknownCredential !== "function") {
    return;
  }
  if (!rpId || !isValidBase64Url(credentialId)) {
    return;
  }
  try {
    await ctor.signalUnknownCredential({ rpId, credentialId });
  } catch (err: unknown) {
    console.warn("SignalUnknownCredential sync warning:", err);
  }
}

/** Synchronize the full list of accepted credential IDs with the passkey provider. */
export async function signalAllAcceptedCredentials(
  rpId: string | undefined,
  userId: string | undefined,
  credentialIds: string[]
): Promise<void> {
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor || typeof ctor.signalAllAcceptedCredentials !== "function") {
    return;
  }
  if (!rpId || !isValidBase64Url(userId) || !credentialIds.every(isValidBase64Url)) {
    return;
  }
  try {
    await ctor.signalAllAcceptedCredentials({
      rpId,
      userId,
      allAcceptedCredentialIds: credentialIds,
    });
  } catch (err: unknown) {
    console.warn("SignalAllAcceptedCredentials sync warning:", err);
  }
}

/** Synchronize updated username/displayName details with the passkey provider. */
export async function signalCurrentUserDetails(
  rpId: string | undefined,
  userId: string | undefined,
  username: string
): Promise<void> {
  const ctor = getPublicKeyCredentialCtor();
  if (!ctor || typeof ctor.signalCurrentUserDetails !== "function") {
    return;
  }
  if (!rpId || !isValidBase64Url(userId) || !username.trim()) {
    return;
  }
  try {
    await ctor.signalCurrentUserDetails({
      rpId,
      userId,
      name: username,
      displayName: username,
    });
  } catch (err: unknown) {
    console.warn("SignalCurrentUserDetails sync warning:", err);
  }
}

/** Return true if a WebAuthn error represents a user cancellation or abort. */
export function isWebAuthnCancelOrAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object" || !("name" in err)) {
    return false;
  }
  return err.name === "NotAllowedError" || err.name === "AbortError";
}

/** Map a WebAuthn client error to a user-friendly message, or null if cancelled. */
export function formatWebAuthnClientError(err: unknown): string | null {
  if (isWebAuthnCancelOrAbortError(err)) {
    return null;
  }
  if (err && typeof err === "object" && "name" in err) {
    if (err.name === "InvalidStateError") {
      return "A passkey from this device or password manager is already registered.";
    }
    if (err.name === "SecurityError") {
      return "Passkeys require HTTPS (or localhost) and a matching domain configuration.";
    }
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return "Passkey operation failed.";
}
