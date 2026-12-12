import os
from pathlib import Path

import pytest

from guard import protocol
from guard.vault import Profile, Vault


def test_encryption_and_sos_lifetime(tmp_path: Path):
    path = tmp_path / "local.vault"
    password = "our vault passphrase"
    vault = Vault.create(path, password, 999)
    owner = Profile(12, "private session credentials")
    vault.add(owner)
    token = vault.issue_password(live=False)
    assert protocol.is_password(token)
    assert "private session" not in repr(vault)
    for plaintext in (token, password, owner.session):
        assert plaintext.encode() not in path.read_bytes()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    assert list(tmp_path.iterdir()) == [path]

    with pytest.raises(ValueError):
        Vault.unlock(path, "wrong passphrase")
    with pytest.raises(ValueError):
        Vault.create(path, password, 1)
    unlocked = Vault.unlock(path, password)
    assert unlocked.find(12) == owner
    assert not unlocked.consume_password("123456", live=False)
    assert unlocked.consume_password(token, live=False)
    assert not Vault.unlock(path, password).consume_password(token, live=False)
    data = path.read_bytes()
    path.write_bytes(data[:50] + bytes([data[50] ^ 1]) + data[51:])
    with pytest.raises(ValueError):
        Vault.unlock(path, password)


def test_changes_to_account_list_or_owner_revoke_password(tmp_path):
    vault = Vault.create(tmp_path / "test.vault", "test passphrase", 2)
    owner = Profile(40, "controller")
    other = Profile(41, "secondary")
    vault.add(owner)
    assert vault.owner_id == 40
    with pytest.raises(ValueError):
        vault.add(owner)
    before = vault.issue_password(live=False)
    vault.add(other)
    assert not vault.consume_password(before, live=False)
    before = vault.issue_password(live=False)
    vault.set_owner(41)
    assert vault.profiles == [other, owner] and vault.owner_id == 41
    assert not vault.consume_password(before, live=False)
    before = vault.issue_password(live=False)
    vault.remove(other)
    assert not vault.owner_id
    assert not vault.consume_password(before, live=False)
    with pytest.raises(ValueError):
        vault.issue_password(live=False)
    vault.set_owner(40)
    replaced = vault.issue_password(live=False)
    assert vault.issue_password(live=False) != replaced
    assert not vault.consume_password(replaced, live=False)


@pytest.mark.parametrize("live", (True, False))
def test_panel_protocol(live):
    ids = [123450000, 843210000, *range(1, protocol.MAX_ACCOUNTS - 1)]
    panel = protocol.new_panel(ids, live)
    encoded = protocol.encode_panel(panel)
    assert str(ids[0]) not in encoded and str(ids[1]) not in encoded
    assert len(encoded) < 4096
    assert protocol.parse_panel(encoded) == panel
    labels = [protocol.button(a, p) for p in panel.accounts for a in protocol.ACTIONS]
    assert len(set(labels)) == 3 * len(ids)
    assert len(set(a.label for a in panel.accounts)) == len(ids)
    assert protocol.parse_panel(encoded.replace("live" if live else "test", "bad", 1)) is None
    assert protocol.parse_panel(encoded + " " + encoded.split(" ")[3]) is None
    assert protocol.parse_panel("/panel abc live") is None
    assert protocol.parse_panel("/panel " + "a" * 12 + " test " + "a" * 12 + ".1234") is None
    with pytest.raises(ValueError):
        protocol.new_panel([1, 1], live)
    assert protocol.is_offline(f"/offline {panel.key}", panel)


@pytest.mark.parametrize("live", (True, False))
def test_sos_password_cannot_cross_modes(tmp_path, live):
    vault = Vault.create(tmp_path / "test.vault", "test passphrase", 2)
    vault.add(Profile(120, "controller"))
    password = vault.issue_password(live=live)
    assert vault.sos_ready(live) and not vault.sos_ready(not live)
    assert not vault.consume_password(password, live=not live)
    assert vault.consume_password(password, live=live)
