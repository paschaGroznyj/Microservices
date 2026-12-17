"""Load the user-secrets keyring without exporting secrets to the environment.

No network at import time. Call once at startup and keep the returned MultiFernet.
"""
import os
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from cryptography.fernet import Fernet, MultiFernet


class KeyringError(RuntimeError):
    """Safe to log: contains no response bodies, credentials or encryption keys."""


def uses_infisical() -> bool:
    backend = os.getenv("USER_SECRETS_BACKEND", "").strip().lower()
    if backend not in ("", "env", "infisical"):
        raise KeyringError("Unknown USER_SECRETS_BACKEND")
    if backend == "env":
        if os.getenv("INFISICAL_URL"):
            raise KeyringError("Conflicting env backend and INFISICAL_URL")
        return False
    return backend == "infisical" or bool(os.getenv("INFISICAL_URL"))


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise KeyringError(f"Missing {name}")
    return value


def _keyring(raw: str) -> MultiFernet:
    try:
        keys = [Fernet(k.strip()) for k in raw.split(",") if k.strip()]
        if not keys:
            raise ValueError()
        return MultiFernet(keys)
    except Exception:
        raise KeyringError("Empty or invalid user-secrets Fernet keyring") from None


def _client_secret() -> str:
    filename = os.getenv("INFISICAL_CLIENT_SECRET_FILE", "").strip()
    if filename:
        if os.getenv("INFISICAL_CLIENT_SECRET"):
            raise KeyringError("Configure only one Infisical client secret source")
        try:
            value = Path(filename).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise KeyringError("Cannot read Infisical client secret file") from None
        if not value:
            raise KeyringError("Empty Infisical client secret file")
        return value
    return _required("INFISICAL_CLIENT_SECRET")


def _json(response: httpx.Response) -> dict:
    try:
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, UnicodeError):
        raise KeyringError("Invalid Infisical JSON response") from None


def _request(client: httpx.Client, method: str, url: str, **kwargs) -> dict:
    # Retry only temporary failures, never log exception text/response bodies.
    for attempt in range(3):
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError:
            if attempt == 2:
                raise KeyringError("Infisical transport failure") from None
        else:
            if response.status_code == 200:
                return _json(response)
            if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise KeyringError(f"Infisical request failed (HTTP {response.status_code})")
        time.sleep(0.25 * (2 ** attempt))
    raise KeyringError("Infisical request failed")  # defensive


def load_keyring(*, allow_missing: bool = False) -> MultiFernet | None:
    """Infisical is authoritative: errors NEVER fall back to env keys.

    In legacy env mode, allow_missing preserves the agent's optional-key behavior.
    Infisical v4 API, Universal Auth; no SDK, disk cache, env mutation or key logging.
    """
    if not uses_infisical():
        raw = os.getenv("USER_SECRETS_KEYS") or os.getenv("FERNET_KEY") or ""
        if not raw and allow_missing:
            return None
        return _keyring(raw)

    url = _required("INFISICAL_URL").rstrip("/")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise KeyringError("INFISICAL_URL must be an HTTPS origin without credentials")
    project = _required("INFISICAL_PROJECT_ID")
    environment = _required("INFISICAL_ENV")
    identity = _required("INFISICAL_CLIENT_ID")
    credential = _client_secret()
    secret_path = os.getenv("INFISICAL_SECRET_PATH", "/augent").strip()
    secret_name = os.getenv("INFISICAL_SECRET_NAME", "USER_SECRETS_KEYS").strip()
    if not secret_path.startswith("/") or not secret_name or "/" in secret_name:
        raise KeyringError("Invalid Infisical secret path/name")
    try:
        timeout = float(os.getenv("INFISICAL_TIMEOUT_SECONDS", "10"))
        if not 0 < timeout <= 60:
            raise ValueError()
    except ValueError:
        raise KeyringError("INFISICAL_TIMEOUT_SECONDS must be in (0, 60]") from None
    # trust_env=False: no accidental proxy forwarding or inherited TLS bypass.
    # Private CA is explicit; never support verify=False. Redirects are forbidden.
    ca = os.getenv("INFISICAL_CA_BUNDLE") or True
    try:
        with httpx.Client(timeout=timeout, verify=ca, trust_env=False,
                          follow_redirects=False) as client:
            login = _request(client, "POST", f"{url}/api/v1/auth/universal-auth/login",
                             json={"clientId": identity, "clientSecret": credential})
            token = login.get("accessToken")
            if not isinstance(token, str) or not token:
                raise KeyringError("Infisical login returned no access token")
            data = _request(client, "GET", f"{url}/api/v4/secrets/{quote(secret_name, safe='')}",
                            headers={"Authorization": f"Bearer {token}"},
                            params={"projectId": project, "environment": environment,
                                    "secretPath": secret_path, "type": "shared",
                                    "expandSecretReferences": "false"})
            secret = data.get("secret")
            raw = secret.get("secretValue") if isinstance(secret, dict) else None
            if not isinstance(raw, str):
                raise KeyringError("Infisical returned no secret value")
            return _keyring(raw)
    except KeyringError:
        raise
    except Exception:
        # Includes invalid CA paths, malformed headers, etc. Do not leak inputs.
        raise KeyringError("Infisical keyring initialization failed") from None
