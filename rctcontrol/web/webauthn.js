/* Passkeys (WebAuthn): Umwandlung zwischen JSON-Optionen des Servers und der Browser-API. */
"use strict";

const Passkey = (() => {
  const b64uToBuf = (s) => {
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const bin = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0)).buffer;
  };
  const bufToB64u = (buf) => {
    let bin = "";
    new Uint8Array(buf).forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };

  const supported = () => !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);

  function creationOptions(o) {
    if (PublicKeyCredential.parseCreationOptionsFromJSON) return PublicKeyCredential.parseCreationOptionsFromJSON(o);
    return {
      ...o,
      challenge: b64uToBuf(o.challenge),
      user: { ...o.user, id: b64uToBuf(o.user.id) },
      excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64uToBuf(c.id) })),
    };
  }

  function requestOptions(o) {
    if (PublicKeyCredential.parseRequestOptionsFromJSON) return PublicKeyCredential.parseRequestOptionsFromJSON(o);
    return {
      ...o,
      challenge: b64uToBuf(o.challenge),
      allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64uToBuf(c.id) })),
    };
  }

  function toJSON(cred) {
    if (typeof cred.toJSON === "function") {
      try { return cred.toJSON(); } catch { /* manche Browser: unvollständig – selbst bauen */ }
    }
    const r = cred.response;
    const out = { id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
                  clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
                  authenticatorAttachment: cred.authenticatorAttachment || undefined, response: {} };
    out.response.clientDataJSON = bufToB64u(r.clientDataJSON);
    if (r.attestationObject) {
      out.response.attestationObject = bufToB64u(r.attestationObject);
      if (r.getTransports) out.response.transports = r.getTransports();
    }
    if (r.authenticatorData) {
      out.response.authenticatorData = bufToB64u(r.authenticatorData);
      out.response.signature = bufToB64u(r.signature);
      if (r.userHandle) out.response.userHandle = bufToB64u(r.userHandle);
    }
    return out;
  }

  async function post(path, body) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-RCT-Control": "1" },
                                    body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null;
    try { data = await res.json(); } catch { /* leer */ }
    if (!res.ok) throw new Error((data && data.detail) || `Fehler ${res.status}`);
    return data;
  }

  const friendly = (e) => (e && e.name === "NotAllowedError" ? "Abgebrochen oder Zeit abgelaufen"
    : e && e.name === "InvalidStateError" ? "Dieser Passkey ist schon registriert" : (e && e.message) || String(e));

  async function register(name) {
    const { challenge_id, options } = await post("/api/auth/passkey/register/options");
    let cred;
    try { cred = await navigator.credentials.create({ publicKey: creationOptions(options) }); } catch (e) { throw new Error(friendly(e)); }
    return post("/api/auth/passkey/register/verify", { challenge_id, credential: toJSON(cred), name });
  }

  async function login(remember) {
    const { challenge_id, options } = await post("/api/auth/passkey/login/options");
    let cred;
    try { cred = await navigator.credentials.get({ publicKey: requestOptions(options) }); } catch (e) { throw new Error(friendly(e)); }
    return post("/api/auth/passkey/login/verify", { challenge_id, credential: toJSON(cred), remember });
  }

  return { supported, register, login };
})();
