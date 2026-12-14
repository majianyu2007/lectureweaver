"""Tests for credential storage, macOS `/usr/bin/security` backend, and Keychain hygiene."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lectureweaver import secrets as S


# ---------------------------------------------------------------------------
# Quoting & `-g` parser unit tests (cross-platform)
# ---------------------------------------------------------------------------


def test_quote_security_arg_escapes_and_rejects_control_chars():
    assert S._quote_security_arg("nwafu:2024010001") == '"nwafu:2024010001"'
    assert S._quote_security_arg('a "b" \\ c $HOME `id`') == '"a \\"b\\" \\\\ c $HOME `id`"'
    assert S._quote_security_arg("apikey:中文 名") == '"apikey:中文 名"'
    for bad in ("acct\nadd-generic-password", "acct\rfoo", "acct\x00bar"):
        with pytest.raises(ValueError):
            S._quote_security_arg(bad)


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("password: \n", ""),
        ("password:\n", ""),
        ('password: ""\n', ""),
        ('password: "simple123"\n', "simple123"),
        ('password: """\n', '"'),
        ('password: """"\n', '""'),
        ('password: "  spaced  "\n', "  spaced  "),
        ('password: "deadbeef0123456789abcdef"\n', "deadbeef0123456789abcdef"),
        ('password: "0x1234"\n', "0x1234"),
        ('password: "{"access_token": "ya29.abc", "scope": "drive.file"}"\n', '{"access_token": "ya29.abc", "scope": "drive.file"}'),
        ('password: "$HOME `id` \'single\'"\n', "$HOME `id` 'single'"),
        (
            'password: 0x70407373E4B8ADE696870A6C696E6532  "p@ss\\344\\270\\255\\346\\226\\207\\012line2"\n',
            "p@ss中文\nline2",
        ),
        (
            'password: 0x615C6209630D640065  "a\\134b\\011c\\015d\\000e"\n',
            "a\\b\tc\rd\x00e",
        ),
        (
            'some debug line\npassword: "after-preamble"\ntrailing info\n',
            "after-preamble",
        ),
    ],
)
def test_parse_security_g_password_lossless(stderr, expected):
    assert S._parse_security_g_password(stderr) == expected


def test_parse_security_g_password_errors_do_not_leak_secret():
    with pytest.raises(ValueError) as exc1:
        S._parse_security_g_password("no password line here\n")
    assert "no password line" not in str(exc1.value)

    with pytest.raises(ValueError) as exc2:
        S._parse_security_g_password("password: 0xZZZZ  super_secret_token\n")
    assert "super_secret_token" not in str(exc2.value)

    with pytest.raises(ValueError) as exc3:
        S._parse_security_g_password("password: unquoted_super_secret\n")
    assert "unquoted_super_secret" not in str(exc3.value)


# ---------------------------------------------------------------------------
# Mocked macOS `/usr/bin/security` backend tests (cross-platform)
# ---------------------------------------------------------------------------


def _enable_mock_mac_backend(monkeypatch, calls, handler):
    monkeypatch.delenv("LW_NO_KEYCHAIN", raising=False)
    monkeypatch.setattr(S.sys, "platform", "darwin")
    monkeypatch.setattr(S, "_mac_security", lambda: S._MacSecurityBackend())

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), kwargs))
        return handler(list(cmd), kwargs)

    monkeypatch.setattr(S.subprocess, "run", fake_run)


def test_mac_set_secret_uses_stdin_hex_never_argv_and_cleans_fallback(monkeypatch):
    # Pre-seed stale fallback entry
    S.write_private(S._fallback_file(), json.dumps({"nwafu:u1": "old_fallback"}))

    calls = []
    secret_val = 'My$ecret"中文\nLine2'

    def handler(cmd, kwargs):
        if cmd[1] == "delete-generic-password":
            return SimpleNamespace(returncode=44, stdout="", stderr="")
        if cmd[1] == "-i":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    S.set_secret("nwafu:u1", secret_val)

    assert len(calls) == 2
    del_cmd, del_kw = calls[0]
    add_cmd, add_kw = calls[1]

    assert del_cmd == ["/usr/bin/security", "delete-generic-password", "-s", S.SERVICE, "-a", "nwafu:u1"]
    assert del_kw["stdin"] is subprocess.DEVNULL

    # Secret must NEVER appear in argv (neither plaintext nor hex)
    assert add_cmd == ["/usr/bin/security", "-i"]
    hex_val = secret_val.encode("utf-8").hex()
    assert all(secret_val not in arg and hex_val not in arg for arg in add_cmd)
    assert f'-X "{hex_val}"' in add_kw["input"]
    assert '-T "/usr/bin/security"' in add_kw["input"]
    assert '-a "nwafu:u1"' in add_kw["input"]

    # Stale fallback entry was cleaned and empty file removed
    assert not S._fallback_file().exists()


def test_mac_set_secret_oversized_falls_back_and_clears_stale_keychain(monkeypatch):
    calls = []
    big_secret = "x" * 2500  # hex = 5000 chars > 4000-byte security -i buffer

    def handler(cmd, kwargs):
        assert cmd[1] != "-i", "Oversized payload must never be sent to security -i"
        if cmd[1] == "delete-generic-password":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    S.set_secret("gdrive:token", big_secret)

    # Stale keychain entry was deleted, and fallback file holds the oversized secret
    assert len(calls) == 1
    assert calls[0][0][1] == "delete-generic-password"
    assert S._read_fallback()["gdrive:token"] == big_secret
    if os.name == "posix":
        assert (S._fallback_file().stat().st_mode & 0o777) == 0o600


def test_mac_set_secret_locked_keychain_falls_back_without_calling_add(monkeypatch):
    calls = []

    def handler(cmd, kwargs):
        if cmd[1] == "delete-generic-password":
            return SimpleNamespace(returncode=36, stdout="", stderr="User interaction is not allowed.")
        raise AssertionError(f"Should not invoke {cmd} after locked keychain error")

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    S.set_secret("nwafu:locked", "pw123")

    assert len(calls) == 1
    assert S._read_fallback()["nwafu:locked"] == "pw123"


def test_mac_get_secret_handles_not_found_locked_and_canceled(monkeypatch):
    S.write_private(S._fallback_file(), json.dumps({"fb:acct": "from_fb"}))
    calls = []
    rc_map = {"missing": 44, "locked": 36, "canceled": 128, "fb:acct": 44, "ok": 0}

    def handler(cmd, kwargs):
        acct = cmd[cmd.index("-a") + 1]
        assert "-g" in cmd and "-w" not in cmd
        rc = rc_map[acct]
        err = 'password: "found_val"\n' if rc == 0 else "error\n"
        return SimpleNamespace(returncode=rc, stdout="", stderr=err)

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    assert S.get_secret("ok") == "found_val"
    assert S.get_secret("missing") is None
    assert S.get_secret("locked") is None
    assert S.get_secret("canceled") is None
    assert S.get_secret("fb:acct") == "from_fb"


def test_mac_has_secret_uses_attributes_only_without_g_or_w(monkeypatch):
    S.write_private(S._fallback_file(), json.dumps({"fb:only": "val"}))
    calls = []

    def handler(cmd, kwargs):
        assert cmd[:2] == ["/usr/bin/security", "find-generic-password"]
        assert "-g" not in cmd and "-w" not in cmd
        acct = cmd[cmd.index("-a") + 1]
        return SimpleNamespace(returncode=0 if acct == "kc:item" else 44, stdout="", stderr="")

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    assert S.has_secret("kc:item") is True
    assert S.has_secret("fb:only") is True
    assert S.has_secret("nowhere") is False


def test_mac_delete_secret_cleans_both_keychain_and_fallback(monkeypatch):
    S.write_private(S._fallback_file(), json.dumps({"acct:1": "v1", "acct:2": "v2"}))
    calls = []

    def handler(cmd, kwargs):
        acct = cmd[cmd.index("-a") + 1]
        return SimpleNamespace(returncode=0 if acct == "acct:kc" else 44, stdout="", stderr="")

    _enable_mock_mac_backend(monkeypatch, calls, handler)
    assert S.delete_secret("acct:kc") is True
    assert S.delete_secret("acct:1") is True
    assert S.delete_secret("acct:missing") is False
    assert S._read_fallback() == {"acct:2": "v2"}
    assert S.delete_secret("acct:2") is True
    assert not S._fallback_file().exists()


def test_non_macos_keeps_keyring_backend_intact(monkeypatch):
    monkeypatch.delenv("LW_NO_KEYCHAIN", raising=False)
    monkeypatch.setattr(S.sys, "platform", "linux")
    assert S._mac_security() is None

    store: dict[tuple[str, str], str] = {}

    class FakeKeyringMod:
        @staticmethod
        def set_password(svc, acct, val):
            store[(svc, acct)] = val

        @staticmethod
        def get_password(svc, acct):
            return store.get((svc, acct))

        @staticmethod
        def delete_password(svc, acct):
            if (svc, acct) not in store:
                raise KeyError(acct)
            del store[(svc, acct)]

        @staticmethod
        def get_keyring():
            class DummyBackend:
                __module__ = "keyring.backends.SecretService"

            return DummyBackend()

    monkeypatch.setattr(S, "_keyring", lambda: FakeKeyringMod)
    assert "Secret Service" in S.backend_name()
    S.set_secret("nwafu:linux", "pw")
    assert S.has_secret("nwafu:linux") is True
    assert S.get_secret("nwafu:linux") == "pw"
    assert S.delete_secret("nwafu:linux") is True
    assert S.has_secret("nwafu:linux") is False


def test_lw_no_keychain_disables_mac_security(monkeypatch):
    monkeypatch.setenv("LW_NO_KEYCHAIN", "1")
    monkeypatch.setattr(S.sys, "platform", "darwin")
    assert S._mac_security() is None
    assert "本机私有文件" in S.backend_name()


# ---------------------------------------------------------------------------
# Caller hygiene tests: existence checks never decrypt, login saves once
# ---------------------------------------------------------------------------


def test_session_status_uses_has_secret_not_get_secret(monkeypatch):
    from lectureweaver.config import MachineConfig
    from lectureweaver.session import Session

    cfg = MachineConfig(username="2024010001")
    cfg.save()
    S.set_secret("nwafu:2024010001", "pw")

    def boom(_acct):
        raise AssertionError("Session.status() must not call get_secret()")

    monkeypatch.setattr("lectureweaver.session.get_secret", boom)
    s = Session()
    try:
        st = s.status()
        assert st["password_in_keychain"] is True
    finally:
        s.close()


def test_session_interactive_login_deduplicates_set_secret(monkeypatch):
    from lectureweaver.platform.ylb import YlbToken
    from lectureweaver.session import Session

    saved_calls = []

    def fake_set_secret(acct, val):
        saved_calls.append((acct, val))

    def fake_login(cas, username, password, ui, service, totp_secret=None):
        if cas.on_first_factor_ok:
            cas.on_first_factor_ok()
        return object()

    monkeypatch.setattr("lectureweaver.session.set_secret", fake_set_secret)
    monkeypatch.setattr("lectureweaver.session.interactive.login", fake_login)
    monkeypatch.setattr(
        "lectureweaver.session.YlbClient.token_from_service_response",
        staticmethod(lambda http, resp: YlbToken(user_id="1", session_id="s", client_id="c")),
    )

    s = Session()
    monkeypatch.setattr(s.cas, "ensure_fingerprint", lambda: None)
    try:
        s.interactive_login("2024010001", "secret_pw", prompter=object(), save_password=True)
    finally:
        s.close()

    assert saved_calls == [("nwafu:2024010001", "secret_pw")]


def test_gdrive_account_status_without_scope_does_not_decrypt(monkeypatch):
    from lectureweaver import notebooklm as NB

    S.set_secret(NB.GDRIVE_CLIENT_KEY, json.dumps({"client_id": "id", "client_secret": "sec"}))
    S.set_secret(NB.GDRIVE_TOKEN_KEY, json.dumps({"access_token": "tok", "refresh_token": "ref", "scope": NB.GDRIVE_SCOPE}))

    def boom(_acct):
        raise AssertionError("gdrive_account_status(include_scope=False) must not call get_secret()")

    monkeypatch.setattr(NB, "get_secret", boom)
    st = NB.gdrive_account_status(include_scope=False)
    assert st == {"logged_in": True, "has_client_config": True, "scope": None}


def test_provider_list_uses_has_secret_not_get_secret(kb, monkeypatch, capsys):
    from lectureweaver import commands

    kb.set_setting(
        "providers",
        {"demo": {"base_url": "https://api.example.com/v1", "model": "whisper-1", "kind": "asr-openai-compatible", "monthly_budget_minutes": 60}},
    )
    has_calls = []

    def fake_has_secret(acct):
        has_calls.append(acct)
        return acct == "apikey:demo"

    def boom(_acct):
        raise AssertionError("cmd_provider_list must not call get_secret()")

    monkeypatch.setattr(S, "has_secret", fake_has_secret)
    monkeypatch.setattr(S, "get_secret", boom)
    commands.cmd_provider_list(SimpleNamespace(json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["demo"]["has_key"] is True
    assert has_calls == ["apikey:demo"]


def test_doctor_uses_has_secret_not_get_secret(kb, monkeypatch, capsys):
    from lectureweaver import commands
    from lectureweaver.config import MachineConfig

    cfg = MachineConfig(username="2024010001")
    cfg.save()

    has_calls = []

    def fake_has_secret(acct):
        has_calls.append(acct)
        return acct == "nwafu:2024010001"

    def boom(_acct):
        raise AssertionError("cmd_doctor must not call get_secret()")

    monkeypatch.setattr(S, "has_secret", fake_has_secret)
    monkeypatch.setattr(S, "get_secret", boom)
    monkeypatch.setattr("lectureweaver.notebooklm.has_secret", fake_has_secret)
    monkeypatch.setattr("lectureweaver.notebooklm.get_secret", boom)
    monkeypatch.setattr(
        "lectureweaver.updater.check_updates",
        lambda timeout=4.0: {
            "lectureweaver": {"checked": False, "update_available": False, "summary": "ok"},
            "dependencies": [],
            "any_update": False,
        },
    )

    commands.cmd_doctor(SimpleNamespace(json=True))
    checks = json.loads(capsys.readouterr().out)
    pw_check = next(c for c in checks if c["name"] == "学号与密码")
    assert pw_check["ok"] is True
    assert "nwafu:2024010001" in has_calls


# ---------------------------------------------------------------------------
# Real macOS disposable-keychain integration test (NEVER touches login.keychain-db)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS /usr/bin/security integration test")
def test_mac_security_real_disposable_keychain_roundtrip(tmp_path: Path):
    kc = tmp_path / "lw_disposable_test.keychain-db"
    kc_str = str(kc)
    backend = S._MacSecurityBackend(service="LectureWeaverTest", keychain=kc_str)
    try:
        subprocess.run(["/usr/bin/security", "create-keychain", "-p", "testpass", kc_str], check=True, stdin=subprocess.DEVNULL, capture_output=True)
        subprocess.run(["/usr/bin/security", "set-keychain-settings", kc_str], check=True, stdin=subprocess.DEVNULL, capture_output=True)
        subprocess.run(["/usr/bin/security", "unlock-keychain", "-p", "testpass", kc_str], check=True, stdin=subprocess.DEVNULL, capture_output=True)
        cases = {
            "nwafu:2024010001": 'p@ssw0rd! "quoted" \\slash',
            "apikey:hex-looking": "deadbeef0123456789abcdef",
            "apikey:0x-prefix": "0x1234",
            "apikey:quote": '"',
            "apikey:dquote": '""',
            "apikey:spaces": "  abc  ",
            "apikey:utf8-multiline": "p@ss中文\nline2\ttab\rcr",
            "apikey:empty": "",
            "gdrive:token": json.dumps({"access_token": "ya29.abc", "refresh_token": "1//xyz", "scope": "drive.file"}),
            'apikey:a"b\\c': "special_acct_val",
            "apikey:with space": "space_acct_val",
            "apikey:中文名": "unicode_acct_val",
        }

        for acct, val in cases.items():
            assert backend.has_password(acct) is False
            assert backend.set_password(acct, val) is True
            assert backend.has_password(acct) is True
            assert backend.get_password(acct) == val

        # Update existing item cleanly and confirm ACL binds to Apple-signed /usr/bin/security
        assert backend.set_password("nwafu:2024010001", "updated_密码_2026") is True
        assert backend.get_password("nwafu:2024010001") == "updated_密码_2026"

        dump = subprocess.run(
            ["/usr/bin/security", "dump-keychain", "-a", kc_str],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
        assert "/usr/bin/security" in dump
        assert 'identifier "com.apple.security" and anchor apple' in dump

        # Oversized payload returns False and deletes stale smaller Keychain entry
        assert backend.set_password("nwafu:2024010001", "A" * 2500) is False
        assert backend.has_password("nwafu:2024010001") is False
        assert backend.get_password("nwafu:2024010001") is None

        # Delete roundtrip
        assert backend.delete_password("apikey:hex-looking") is True
        assert backend.has_password("apikey:hex-looking") is False
        assert backend.delete_password("apikey:hex-looking") is False
    finally:
        subprocess.run(["/usr/bin/security", "delete-keychain", kc_str], stdin=subprocess.DEVNULL, capture_output=True)
        kc.unlink(missing_ok=True)
