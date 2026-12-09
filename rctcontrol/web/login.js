"use strict";

(async () => {
  const $ = (s) => document.querySelector(s);
  const err = $("#err");
  const done = () => { location.replace("/"); };

  let status = {};
  try { status = await (await fetch("/api/auth/status")).json(); } catch { /* egal */ }
  if (!status.enabled || status.logged_in) { done(); return; }
  const pkPrimary = status.passkeys_possible && status.passkey_count > 0 && Passkey.supported();
  $("#pk-block").hidden = !pkPrimary;
  if (pkPrimary) $("#pw-login").classList.remove("primary"); else $("#pw-login").classList.add("primary");

  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    const btn = $("#pw-login");
    btn.disabled = true;
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json", "X-RCT-Control": "1" },
        body: JSON.stringify({ password: $("#password").value, remember: $("#remember").checked }),
      });
      if (res.ok) { done(); return; }
      const data = await res.json().catch(() => ({}));
      err.textContent = data.detail || `Fehler ${res.status}`;
      $("#password").select();
    } catch {
      err.textContent = "Server nicht erreichbar";
    } finally {
      btn.disabled = false;
    }
  });

  $("#pk-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    const btn = $("#pk-login");
    btn.disabled = true;
    try {
      await Passkey.login($("#remember").checked);
      done();
    } catch (ex) {
      err.textContent = ex.message;
    } finally {
      btn.disabled = false;
    }
  });
})();
