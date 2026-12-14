"""Credential storage, kept out of the knowledge base, notes, logs and backups.

Passwords and API keys go to the operating system's credential store:

* macOS: Apple-signed ``/usr/bin/security`` (generic password items under
  service ``LectureWeaver``). Binding the Keychain ACL to SIP-protected
  ``/usr/bin/security`` (``identifier "com.apple.security" and anchor apple``)
  rather than the ad-hoc signed ``uv``/Python interpreter prevents Keychain
  re-authorization popups when ``lw``, ``uv`` tools, or Python are updated.
  Secrets are written via ``security -i`` stdin with ``-X <hex>`` so they
  never appear in process ``argv``.
* Windows / Linux: ``keyring`` (Windows Credential Manager, or Secret Service
  such as GNOME Keyring / KWallet).

Where no credential store is usable (e.g. a headless Linux box, locked
Keychain, or ``LW_NO_KEYCHAIN=1``) a JSON file in the machine state dir is
used, readable only by the current user (POSIX ``0600``).

Session cookies and platform tokens are short-lived and large, so they always
live in that private state dir (``secrets/session.json``), never in the
knowledge base.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import secrets_dir

SERVICE = "LectureWeaver"

_MAC_SECURITY_BIN = "/usr/bin/security"
# Apple's `/usr/bin/security -i` reads lines into a 4096-byte buffer; stay safely
# below that limit so large payloads fall back cleanly instead of truncating.
_MAC_SECURITY_MAX_LINE_BYTES = 4000
_MAC_SECURITY_READ_TIMEOUT = 120.0
_MAC_SECURITY_FAST_TIMEOUT = 15.0
_SECURITY_HEX_RE = re.compile(r"^ 0x([0-9A-Fa-f]+)(?:\s|$)")


def _quote_security_arg(value: str) -> str:
    """Quote an argument for ``/usr/bin/security -i`` interactive stdin mode."""
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError("Unsupported control character in security argument")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_security_g_password(stderr: str) -> str:
    """Parse the lossless ``password:`` line emitted by ``security find-generic-password -g``.

    Unlike ``-w`` (which silently outputs unprefixed hex for non-ASCII or
    multiline passwords, colliding with real hex-looking ASCII secrets), ``-g``
    unambiguously distinguishes:

    * ``password: `` -> empty string
    * ``password: 0x<HEX> ...`` -> raw UTF-8 bytes encoded as hex
    * ``password: "<ASCII>"`` -> literal printable ASCII (even if ``"0x..."``)
    """
    for line in stderr.splitlines():
        if not line.startswith("password:"):
            continue
        rest = line[len("password:"):]
        if rest in ("", " "):
            return ""
        if rest.startswith(" 0x"):
            m = _SECURITY_HEX_RE.match(rest)
            if not m:
                raise ValueError("Invalid hex password format from security -g")
            return bytes.fromhex(m.group(1)).decode("utf-8")
        if rest.startswith(' "') and rest.endswith('"') and len(rest) >= 3:
            return rest[2:-1]
        raise ValueError("Unrecognized password format from security -g")
    raise ValueError("Missing password line in security -g output")


class _MacSecurityBackend:
    """macOS Keychain backend backed by Apple-signed ``/usr/bin/security``."""

    def __init__(
        self,
        service: str = SERVICE,
        keychain: str | None = None,
        security_bin: str = _MAC_SECURITY_BIN,
    ):
        self.service = service
        self.keychain = keychain
        self.security_bin = security_bin

    def _kc_args(self) -> list[str]:
        return [self.keychain] if self.keychain else []

    def has_password(self, account: str) -> bool:
        """Check whether an item exists via attributes only (no decrypt prompt)."""
        r = subprocess.run(
            [self.security_bin, "find-generic-password", "-s", self.service, "-a", account, *self._kc_args()],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_MAC_SECURITY_FAST_TIMEOUT,
        )
        if r.returncode == 0:
            return True
        if r.returncode == 44:
            return False
        raise RuntimeError(f"security find-generic-password failed (rc={r.returncode})")

    def get_password(self, account: str) -> str | None:
        r = subprocess.run(
            [self.security_bin, "find-generic-password", "-s", self.service, "-a", account, "-g", *self._kc_args()],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_MAC_SECURITY_READ_TIMEOUT,
        )
        if r.returncode == 44:
            return None
        if r.returncode != 0:
            raise RuntimeError(f"security find-generic-password -g failed (rc={r.returncode})")
        return _parse_security_g_password(r.stderr)

    def delete_password(self, account: str) -> bool:
        r = subprocess.run(
            [self.security_bin, "delete-generic-password", "-s", self.service, "-a", account, *self._kc_args()],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_MAC_SECURITY_FAST_TIMEOUT,
        )
        if r.returncode == 0:
            return True
        if r.returncode == 44:
            return False
        raise RuntimeError(f"security delete-generic-password failed (rc={r.returncode})")

    def set_password(self, account: str, value: str) -> bool:
        """Write an item via ``security -i`` stdin with ``-X <hex>`` and ``-T /usr/bin/security``.

        Returns ``True`` if stored in Keychain, or ``False`` if the payload
        exceeds ``security -i``'s line buffer or the Keychain is unavailable.
        """
        hex_val = value.encode("utf-8").hex()
        parts = [
            "add-generic-password",
            "-s",
            _quote_security_arg(self.service),
            "-a",
            _quote_security_arg(account),
            "-X",
            f'"{hex_val}"',
            "-T",
            _quote_security_arg(self.security_bin),
        ]
        if self.keychain:
            parts.append(_quote_security_arg(self.keychain))
        line = " ".join(parts) + "\n"

        if len(line.encode("utf-8")) >= _MAC_SECURITY_MAX_LINE_BYTES:
            # Remove any stale smaller Keychain item so fallback isn't shadowed on read.
            try:
                self.delete_password(account)
            except Exception:  # noqa: BLE001
                pass
            return False

        # Delete first so legacy items owned by an ad-hoc Python binary are cleanly
        # replaced with an ACL trusting Apple-signed `/usr/bin/security` (`-U` does
        # not update an existing item's ACL). If Keychain is locked, delete raises
        # and we fall back without modifying anything.
        self.delete_password(account)

        r = subprocess.run(
            [self.security_bin, "-i"],
            input=line,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_MAC_SECURITY_READ_TIMEOUT,
        )
        return r.returncode == 0


def _mac_security() -> _MacSecurityBackend | None:
    """Return the macOS ``/usr/bin/security`` backend when enabled and available."""
    if os.environ.get("LW_NO_KEYCHAIN"):
        return None
    if sys.platform != "darwin":
        return None
    if not Path(_MAC_SECURITY_BIN).is_file():
        return None
    return _MacSecurityBackend()


def _keyring():
    """The usable keyring module, or None (disabled, missing or no backend)."""
    if os.environ.get("LW_NO_KEYCHAIN"):
        return None
    try:
        import keyring
        from keyring.backends import fail
    except ImportError:
        return None
    try:
        kr = keyring.get_keyring()
    except Exception:  # noqa: BLE001 - broken backend configuration
        return None
    if isinstance(kr, fail.Keyring) or type(kr).__name__ in ("ChainerBackend",) and not getattr(kr, "backends", None):
        return None
    return keyring


def backend_name() -> str:
    if _mac_security() is not None:
        return "macOS 钥匙串"
    kr = _keyring()
    if kr is None:
        return f"本机私有文件（{_fallback_file()}）"
    name = type(kr.get_keyring()).__module__
    if "macOS" in name or sys.platform == "darwin":
        return "macOS 钥匙串"
    if "Windows" in name:
        return "Windows 凭据管理器"
    return "系统密钥环（Secret Service）"


def _fallback_file() -> Path:
    return secrets_dir() / "keystore.json"


def _read_fallback() -> dict[str, str]:
    p = _fallback_file()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _remove_fallback_key(account: str) -> bool:
    p = _fallback_file()
    if not p.exists():
        return False
    data = _read_fallback()
    if data.pop(account, None) is None:
        return False
    if data:
        write_private(p, json.dumps(data))
    else:
        p.unlink(missing_ok=True)
    return True


def write_private(path: Path, text: str) -> None:
    """Write a file only the current user can read (POSIX 0600; on Windows
    the per-user profile directory already restricts access)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if os.name == "posix":
        os.chmod(path, 0o600)


def set_secret(account: str, value: str) -> None:
    mac = _mac_security()
    if mac is not None:
        try:
            if mac.set_password(account, value):
                _remove_fallback_key(account)
                return
        except Exception:  # noqa: BLE001 - locked/unavailable store: fall back
            pass
    else:
        kr = _keyring()
        if kr is not None:
            try:
                kr.set_password(SERVICE, account, value)
                _remove_fallback_key(account)
                return
            except Exception:  # noqa: BLE001 - locked/unavailable store: fall back
                pass
    data = _read_fallback()
    data[account] = value
    write_private(_fallback_file(), json.dumps(data))


def has_secret(account: str) -> bool:
    """Check whether a secret exists without triggering a macOS Keychain decrypt prompt."""
    mac = _mac_security()
    if mac is not None:
        try:
            if mac.has_password(account):
                return True
        except Exception:  # noqa: BLE001
            pass
        return bool(_read_fallback().get(account))
    return bool(get_secret(account))


def get_secret(account: str) -> str | None:
    mac = _mac_security()
    if mac is not None:
        try:
            v = mac.get_password(account)
            if v is not None:
                return v
        except Exception:  # noqa: BLE001
            pass
        return _read_fallback().get(account)
    kr = _keyring()
    if kr is not None:
        try:
            v = kr.get_password(SERVICE, account)
            if v is not None:
                return v
        except Exception:  # noqa: BLE001
            pass
    return _read_fallback().get(account)


def delete_secret(account: str) -> bool:
    found = False
    mac = _mac_security()
    if mac is not None:
        try:
            found = mac.delete_password(account)
        except Exception:  # noqa: BLE001 - not present / unavailable
            pass
    else:
        kr = _keyring()
        if kr is not None:
            try:
                kr.delete_password(SERVICE, account)
                found = True
            except Exception:  # noqa: BLE001 - not present
                pass
    if _remove_fallback_key(account):
        found = True
    return found


class SessionStore:
    """The cookie jar + platform tokens, one private JSON file."""

    def __init__(self, name: str = "session.json"):
        self.path = secrets_dir() / name

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text("utf-8"))
        except json.JSONDecodeError:
            return {}

    def save(self, data: dict[str, Any]) -> None:
        write_private(self.path, json.dumps(data, ensure_ascii=False))

    def clear(self) -> None:
        if self.path.exists():
            self.path.unlink()


def redact(text: str, *secrets: str | None) -> str:
    """Remove known secret values from a message before it is shown/logged."""
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    return text
