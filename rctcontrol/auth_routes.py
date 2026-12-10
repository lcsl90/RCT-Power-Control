"""HTTP-Endpunkte für Anmeldung, Passwort und Passkeys."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from .auth import MIN_PASSWORD_LEN, SESSION_COOKIE, AuthError, AuthManager

# Ohne Anmeldung erreichbar (alles andere verlangt eine Sitzung, sobald ein Passwort gesetzt ist)
PUBLIC_PATHS = {"/login", "/api/health", "/api/auth/status", "/api/auth/login",
                "/api/auth/passkey/login/options", "/api/auth/passkey/login/verify", "/favicon.ico"}
PUBLIC_PREFIXES = ("/static/",)


class LoginRequest(BaseModel):
    password: str = Field(max_length=256)
    remember: bool = False


class PasswordChange(BaseModel):
    current: str = Field(default="", max_length=256)
    new: str = Field(max_length=256)


class PasskeyFinish(BaseModel):
    challenge_id: str = Field(max_length=64)
    credential: dict
    name: str = Field(default="", max_length=60)
    remember: bool = False


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def build_router(auth: AuthManager, public_url: str | None, login_page: Path) -> APIRouter:
    r = APIRouter()

    @r.get("/login")
    async def login_page_route():
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        return FileResponse(login_page)

    def origin(request: Request) -> tuple[str, str] | None:
        if public_url:
            u = urlsplit(public_url)
            return auth.passkey_origin(u.scheme, u.netloc)
        return auth.passkey_origin(request.url.scheme, request.headers.get("host", ""))

    def set_cookie(request: Request, response: Response, token: str, max_age: int | None) -> None:
        secure = request.url.scheme == "https" or bool(public_url and public_url.startswith("https"))
        response.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True, samesite="lax",
                            secure=secure, path="/")

    def throttle(request: Request) -> None:
        wait = auth.wait_seconds(client_ip(request))
        if wait:
            raise HTTPException(429, f"Zu viele Fehlversuche – bitte {wait} s warten")

    @r.get("/api/auth/status")
    async def status(request: Request) -> dict:
        return {
            "enabled": auth.enabled,
            "logged_in": auth.enabled and auth.check_session(request.cookies.get(SESSION_COOKIE)),
            "passkeys_possible": origin(request) is not None,
            "passkey_count": len(auth.data["passkeys"]),
            "min_password_length": MIN_PASSWORD_LEN,
        }

    @r.post("/api/auth/login")
    async def login(req: LoginRequest, request: Request, response: Response) -> dict:
        throttle(request)
        if not auth.enabled:
            raise HTTPException(400, "Es ist kein Passwort gesetzt")
        if not auth.verify_password(req.password):
            auth.record_failure(client_ip(request))
            raise HTTPException(401, "Passwort falsch")
        auth.record_success(client_ip(request))
        token, max_age = auth.create_session(req.remember, "password")
        set_cookie(request, response, token, max_age)
        return {"ok": True}

    @r.post("/api/auth/logout")
    async def logout(request: Request, response: Response) -> dict:
        auth.drop_session(request.cookies.get(SESSION_COOKIE))
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @r.post("/api/auth/password")
    async def change_password(req: PasswordChange, request: Request, response: Response) -> dict:
        throttle(request)
        first = not auth.enabled
        if not first and not auth.verify_password(req.current):
            auth.record_failure(client_ip(request))
            raise HTTPException(401, "Aktuelles Passwort falsch")
        try:
            auth.set_password(req.new)
        except AuthError as exc:
            raise HTTPException(400, str(exc))
        token, max_age = auth.create_session(True, "password")
        auth.drop_other_sessions(token)       # überall sonst abmelden
        set_cookie(request, response, token, max_age)
        return {"ok": True, "first": first}

    # ------------------------------------------------------------------ Passkeys verwalten
    @r.get("/api/auth/passkeys")
    async def list_passkeys() -> list:
        return auth.passkeys()

    @r.delete("/api/auth/passkeys/{cred_id}")
    async def delete_passkey(cred_id: str) -> dict:
        if not auth.remove_passkey(cred_id):
            raise HTTPException(404, "Passkey nicht gefunden")
        return {"ok": True}

    @r.post("/api/auth/passkey/register/options")
    async def register_options(request: Request) -> dict:
        o = origin(request)
        if o is None:
            raise HTTPException(409, "Passkeys gehen nur über HTTPS mit einem Hostnamen (nicht per IP-Adresse)")
        if not auth.enabled:
            raise HTTPException(409, "Bitte zuerst ein Passwort festlegen")
        cid, challenge = auth.new_challenge("register")
        opts = generate_registration_options(
            rp_id=o[1], rp_name="RCT Control", user_id=auth.user_id, user_name="admin",
            user_display_name="RCT Control", challenge=challenge,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.PREFERRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["id"]))
                                 for p in auth.data["passkeys"]])
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    @r.post("/api/auth/passkey/register/verify")
    async def register_verify(req: PasskeyFinish, request: Request) -> dict:
        o = origin(request)
        if o is None:
            raise HTTPException(409, "Passkeys sind hier nicht möglich")
        try:
            challenge = auth.pop_challenge(req.challenge_id, "register")
            v = verify_registration_response(credential=req.credential, expected_challenge=challenge,
                                             expected_origin=o[0], expected_rp_id=o[1])
        except (AuthError, InvalidRegistrationResponse, ValueError, KeyError) as exc:
            raise HTTPException(400, f"Passkey konnte nicht angelegt werden: {exc}")
        entry = auth.add_passkey(bytes_to_base64url(v.credential_id), bytes_to_base64url(v.credential_public_key),
                                 v.sign_count, req.name, o[1])
        return {k: entry[k] for k in ("id", "name", "created")}

    # ------------------------------------------------------------------ Mit Passkey anmelden
    @r.post("/api/auth/passkey/login/options")
    async def login_options(request: Request) -> dict:
        throttle(request)
        o = origin(request)
        if o is None or not auth.data["passkeys"]:
            raise HTTPException(409, "Passkey-Anmeldung ist hier nicht möglich")
        cid, challenge = auth.new_challenge("login")
        opts = generate_authentication_options(rp_id=o[1], challenge=challenge,
                                               user_verification=UserVerificationRequirement.PREFERRED)
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    @r.post("/api/auth/passkey/login/verify")
    async def login_verify(req: PasskeyFinish, request: Request, response: Response) -> dict:
        throttle(request)
        o = origin(request)
        if o is None:
            raise HTTPException(409, "Passkey-Anmeldung ist hier nicht möglich")
        cred_id = str(req.credential.get("id") or "")
        stored = auth.find_passkey(cred_id)
        try:
            challenge = auth.pop_challenge(req.challenge_id, "login")
            if stored is None:
                raise AuthError("Dieser Passkey ist hier nicht registriert")
            v = verify_authentication_response(
                credential=req.credential, expected_challenge=challenge, expected_rp_id=o[1],
                expected_origin=o[0], credential_public_key=base64url_to_bytes(stored["public_key"]),
                credential_current_sign_count=stored["sign_count"])
        except (AuthError, InvalidAuthenticationResponse, ValueError, KeyError) as exc:
            auth.record_failure(client_ip(request))
            raise HTTPException(401, f"Anmeldung fehlgeschlagen: {exc}")
        auth.record_success(client_ip(request))
        auth.touch_passkey(cred_id, v.new_sign_count)
        token, max_age = auth.create_session(req.remember, "passkey")
        set_cookie(request, response, token, max_age)
        return {"ok": True}

    return r
