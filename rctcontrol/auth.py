"""Anmeldung: Passwort (scrypt) und Passkeys (WebAuthn), Sitzungen per Cookie.

* Ohne gesetztes Passwort ist die Anmeldung aus – das ist nur bei lokaler Bindung
  (127.0.0.1) erlaubt, siehe ``__main__``.
* Sitzungs-Tokens werden nur als SHA-256 gespeichert; ein geleakter Datenordner
  verrät also keine gültigen Sitzungen.
* Fehlversuche werden je IP gebremst (exponentiell, max. 15 min).
* Passkeys brauchen HTTPS mit einem Hostnamen (oder http://localhost) – eine reine
  IP-Adresse lassen die Browser dafür nicht zu.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SESSION_COOKIE = "rct_session"
SESSION_SHORT_S = 12 * 3600           # ohne „angemeldet bleiben“
SESSION_LONG_S = 30 * 24 * 3600       # mit „angemeldet bleiben“
CHALLENGE_TTL_S = 300
MIN_PASSWORD_LEN = 8
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}


def _now() -> float:
    return time.time()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)


class AuthError(Exception):
    """Fehler mit anzeigbarem Text."""


class AuthManager:
    def __init__(self, data_dir: Path, *, initial_password: str | None = None) -> None:
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.data: dict[str, Any] = self._load("auth.json") or {}
        self.data.setdefault("password", None)
        self.data.setdefault("passkeys", [])
        self.data.setdefault("user_id", secrets.token_hex(16))
        self.sessions: dict[str, dict] = self._load("sessions.json") or {}
        self._challenges: dict[str, tuple[bytes, float, str]] = {}
        self._failures: dict[str, tuple[int, float]] = {}
        if initial_password and not self.data["password"]:
            self.set_password(initial_password)
            log.info("Passwort aus der Startkonfiguration übernommen")
        self._prune_sessions()

    # ------------------------------------------------------------------ Dateien
    def _load(self, name: str) -> Any:
        p = self.dir / name
        try:
            return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        except (OSError, json.JSONDecodeError) as exc:
            log.error("%s ist beschädigt (%s)", p, exc)
            return None

    def _save(self, name: str, data: Any) -> None:
        p = self.dir / name
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, p)

    def _save_auth(self) -> None:
        self._save("auth.json", self.data)

    def _save_sessions(self) -> None:
        self._save("sessions.json", self.sessions)

    # ------------------------------------------------------------------ Passwort
    @property
    def enabled(self) -> bool:
        return bool(self.data.get("password"))

    def set_password(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LEN:
            raise AuthError(f"Das Passwort muss mindestens {MIN_PASSWORD_LEN} Zeichen haben")
        salt = secrets.token_bytes(16)
        self.data["password"] = {"salt": salt.hex(), **_SCRYPT,
                                 "hash": _scrypt(password, salt, **_SCRYPT).hex()}
        self._save_auth()

    def verify_password(self, password: str) -> bool:
        pw = self.data.get("password")
        if not pw:
            return False
        calc = _scrypt(password, bytes.fromhex(pw["salt"]), pw["n"], pw["r"], pw["p"])
        return hmac.compare_digest(calc.hex(), pw["hash"])

    # ------------------------------------------------------------------ Bremse für Fehlversuche
    def wait_seconds(self, ip: str) -> int:
        count, until = self._failures.get(ip, (0, 0.0))
        return max(0, int(until - _now() + 0.999))

    def record_failure(self, ip: str) -> None:
        count, _ = self._failures.get(ip, (0, 0.0))
        count += 1
        lock = 0.0 if count < 5 else min(900.0, 30.0 * 2 ** (count - 5))
        self._failures[ip] = (count, _now() + lock)
        log.warning("Fehlgeschlagene Anmeldung von %s (%d. Versuch)", ip, count)

    def record_success(self, ip: str) -> None:
        self._failures.pop(ip, None)

    # ------------------------------------------------------------------ Sitzungen
    def create_session(self, remember: bool, method: str) -> tuple[str, int | None]:
        token = secrets.token_urlsafe(32)
        ttl = SESSION_LONG_S if remember else SESSION_SHORT_S
        self.sessions[_hash_token(token)] = {"created": _now(), "expires": _now() + ttl, "method": method}
        self._prune_sessions()
        self._save_sessions()
        return token, (ttl if remember else None)

    def check_session(self, token: str | None) -> bool:
        if not token:
            return False
        s = self.sessions.get(_hash_token(token))
        return bool(s and s["expires"] > _now())

    def drop_session(self, token: str | None) -> None:
        if token and self.sessions.pop(_hash_token(token), None):
            self._save_sessions()

    def drop_other_sessions(self, keep: str | None) -> None:
        k = _hash_token(keep) if keep else None
        self.sessions = {h: s for h, s in self.sessions.items() if h == k}
        self._save_sessions()

    def _prune_sessions(self) -> None:
        now = _now()
        self.sessions = {h: s for h, s in self.sessions.items() if s.get("expires", 0) > now}

    # ------------------------------------------------------------------ Passkeys
    @staticmethod
    def passkey_origin(scheme: str, host_header: str) -> tuple[str, str] | None:
        """(origin, rp_id) – oder None, wenn Passkeys hier technisch nicht gehen."""
        host = host_header.strip().lower()
        hostname = host.split("]")[0].lstrip("[") if host.startswith("[") else host.rsplit(":", 1)[0]
        if not hostname:
            return None
        try:
            ipaddress.ip_address(hostname)
            return None                      # IP-Adressen sind als Passkey-Domain nicht erlaubt
        except ValueError:
            pass
        if scheme != "https" and hostname != "localhost":
            return None                      # Browser verlangen HTTPS
        return f"{scheme}://{host}", hostname

    def passkeys(self) -> list[dict]:
        return [{k: v for k, v in p.items() if k in ("id", "name", "created", "last_used")}
                for p in self.data["passkeys"]]

    def add_passkey(self, cred_id: str, public_key: str, sign_count: int, name: str, rp_id: str) -> dict:
        entry = {"id": cred_id, "public_key": public_key, "sign_count": sign_count,
                 "name": (name or "Passkey").strip()[:60], "rp_id": rp_id,
                 "created": int(_now()), "last_used": None}
        self.data["passkeys"].append(entry)
        self._save_auth()
        return entry

    def find_passkey(self, cred_id: str) -> dict | None:
        return next((p for p in self.data["passkeys"] if p["id"] == cred_id), None)

    def touch_passkey(self, cred_id: str, sign_count: int) -> None:
        p = self.find_passkey(cred_id)
        if p:
            p["sign_count"], p["last_used"] = sign_count, int(_now())
            self._save_auth()

    def remove_passkey(self, cred_id: str) -> bool:
        before = len(self.data["passkeys"])
        self.data["passkeys"] = [p for p in self.data["passkeys"] if p["id"] != cred_id]
        if len(self.data["passkeys"]) != before:
            self._save_auth()
            return True
        return False

    def new_challenge(self, kind: str) -> tuple[str, bytes]:
        now = _now()
        self._challenges = {k: v for k, v in self._challenges.items() if v[1] > now}
        if len(self._challenges) > 200:      # Schutz gegen Speicher-Flut
            self._challenges.clear()
        cid, challenge = secrets.token_urlsafe(16), secrets.token_bytes(32)
        self._challenges[cid] = (challenge, now + CHALLENGE_TTL_S, kind)
        return cid, challenge

    def pop_challenge(self, cid: str, kind: str) -> bytes:
        entry = self._challenges.pop(cid or "", None)
        if not entry or entry[1] < _now() or entry[2] != kind:
            raise AuthError("Anmeldevorgang abgelaufen – bitte erneut versuchen")
        return entry[0]

    @property
    def user_id(self) -> bytes:
        return bytes.fromhex(self.data["user_id"])
