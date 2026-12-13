/**
 * Safari-first WebAuthn helpers.
 * Key Safari rule: NEVER `await fetch(...)` inside a click handler before calling
 * `navigator.credentials.create()` or `navigator.credentials.get()`.
 * Always pre-decode options ahead of time so the click handler enters WebAuthn synchronously.
 */

export function b64urlToArrayBuffer(b64url: string): ArrayBuffer {
  const padLen = (4 - (b64url.length % 4)) % 4;
  const base64 = (b64url + "=".repeat(padLen)).replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

export function arrayBufferToB64url(buf: ArrayBuffer | Uint8Array): string {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  let binary = "";
  for (let i = 0; i < bytes.byteLength; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export function prepareCreationOptions(raw: Record<string, unknown>): PublicKeyCredentialCreationOptions {
  const user = raw.user as Record<string, unknown>;
  const exclude = (raw.excludeCredentials as Array<Record<string, unknown>> | undefined) || [];
  return {
    ...(raw as unknown as PublicKeyCredentialCreationOptions),
    challenge: b64urlToArrayBuffer(String(raw.challenge)),
    user: {
      ...(user as unknown as PublicKeyCredentialUserEntity),
      id: b64urlToArrayBuffer(String(user.id)),
    },
    excludeCredentials: exclude.map((c) => ({
      ...(c as unknown as PublicKeyCredentialDescriptor),
      id: b64urlToArrayBuffer(String(c.id)),
    })),
  };
}

export function prepareRequestOptions(raw: Record<string, unknown>): PublicKeyCredentialRequestOptions {
  const allow = (raw.allowCredentials as Array<Record<string, unknown>> | undefined) || [];
  return {
    ...(raw as unknown as PublicKeyCredentialRequestOptions),
    challenge: b64urlToArrayBuffer(String(raw.challenge)),
    allowCredentials: allow.map((c) => ({
      ...(c as unknown as PublicKeyCredentialDescriptor),
      id: b64urlToArrayBuffer(String(c.id)),
    })),
  };
}

export function serializeRegistrationCredential(cred: PublicKeyCredential): Record<string, unknown> {
  const resp = cred.response as AuthenticatorAttestationResponse;
  return {
    id: cred.id,
    rawId: arrayBufferToB64url(cred.rawId),
    type: cred.type,
    authenticatorAttachment: cred.authenticatorAttachment ?? "platform",
    response: {
      clientDataJSON: arrayBufferToB64url(resp.clientDataJSON),
      attestationObject: arrayBufferToB64url(resp.attestationObject),
      transports: typeof resp.getTransports === "function" ? resp.getTransports() : ["internal"],
    },
    clientExtensionResults: cred.getClientExtensionResults(),
  };
}

export function serializeAuthenticationCredential(cred: PublicKeyCredential): Record<string, unknown> {
  const resp = cred.response as AuthenticatorAssertionResponse;
  return {
    id: cred.id,
    rawId: arrayBufferToB64url(cred.rawId),
    type: cred.type,
    authenticatorAttachment: cred.authenticatorAttachment ?? "platform",
    response: {
      clientDataJSON: arrayBufferToB64url(resp.clientDataJSON),
      authenticatorData: arrayBufferToB64url(resp.authenticatorData),
      signature: arrayBufferToB64url(resp.signature),
      userHandle: resp.userHandle ? arrayBufferToB64url(resp.userHandle) : null,
    },
    clientExtensionResults: cred.getClientExtensionResults(),
  };
}

export function isWebAuthnSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.PublicKeyCredential !== "undefined" &&
    typeof navigator.credentials !== "undefined"
  );
}
