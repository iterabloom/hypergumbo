# SPDX-License-Identifier: AGPL-3.0-or-later
"""``social init`` / ``whoami``: one ed25519 key, 0600, never overwritten."""

from __future__ import annotations

import stat

import pytest

from hypergumbo_social.identity import (
    IdentityError,
    create_identity,
    is_public_key_hex,
    load_identity,
    verify_signature,
    write_public_key,
)
from hypergumbo_social.paths import identity_path, public_key_path


def test_init_creates_a_0600_key_in_a_0700_directory(xdg):
    path = identity_path()
    ident = create_identity(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert is_public_key_hex(ident.public_key_hex)


def test_second_init_is_refused_and_keeps_the_key(xdg):
    path = identity_path()
    first = create_identity(path)
    before = path.read_bytes()
    with pytest.raises(IdentityError, match="already exists"):
        create_identity(path)
    assert path.read_bytes() == before
    assert load_identity(path).public_key_hex == first.public_key_hex


def test_loaded_key_signs_what_the_public_key_verifies(identity):
    loaded = load_identity(identity_path())
    sig = loaded.sign(b"hello")
    assert verify_signature(identity.public_key_hex, b"hello", sig)
    assert not verify_signature(identity.public_key_hex, b"hellO", sig)


@pytest.mark.parametrize("key,sig", [
    ("zz" * 32, "00" * 64),       # not hex
    ("00" * 31, "00" * 64),       # wrong length
    ("00" * 32, "nothex"),        # bad signature text
])
def test_malformed_verification_inputs_answer_false(key, sig):
    assert verify_signature(key, b"x", sig) is False


def test_missing_and_corrupt_identity_files_are_refused(xdg):
    path = identity_path()
    with pytest.raises(IdentityError, match="social init"):
        load_identity(path)
    path.parent.mkdir(parents=True)
    path.write_text("not a key\n")
    with pytest.raises(IdentityError, match="does not hold"):
        load_identity(path)
    path.write_text("00" * 16 + "\n")
    with pytest.raises(IdentityError, match="wrong length"):
        load_identity(path)


@pytest.mark.parametrize("text,ok", [
    ("a" * 64, True), ("A" * 64, False), ("a" * 63, False), (None, False),
])
def test_public_key_format(text, ok):
    assert is_public_key_hex(text) is ok


# -- the two files' names, and a key made under the old name ---------------------
#
# The private seed and the public key are both 64 hex characters on one line,
# so the file NAMES are what tells a person which one may be given out.


def test_the_file_names_say_which_key_is_private(xdg):
    assert identity_path().name == "identity.private.key"
    assert public_key_path().name == "identity.public.key"
    assert identity_path().parent == public_key_path().parent


def test_the_public_key_file_holds_the_public_key_and_not_the_seed(xdg):
    ident = create_identity(identity_path())
    path = public_key_path()
    write_public_key(path, ident)
    assert path.read_text(encoding="ascii") == ident.public_key_hex + "\n"
    assert ident.seed_hex() not in path.read_text(encoding="ascii")


def test_the_public_key_file_replaces_a_stale_one(xdg):
    ident = create_identity(identity_path())
    path = public_key_path()
    path.write_text("ff" * 32 + "\n")
    write_public_key(path, ident)
    assert path.read_text(encoding="ascii") == ident.public_key_hex + "\n"


def test_the_public_key_file_is_not_written_through_a_link(xdg, tmp_path):
    """A link planted at the public key's name is replaced, and what it
    pointed at is left as it was."""
    ident = create_identity(identity_path())
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("untouched\n")
    public_key_path().symlink_to(elsewhere)
    write_public_key(public_key_path(), ident)
    assert not public_key_path().is_symlink()
    assert public_key_path().read_text(encoding="ascii") == ident.public_key_hex + "\n"
    assert elsewhere.read_text() == "untouched\n"


def test_the_public_key_file_is_never_read_back(xdg):
    """A copy for people: editing it changes nothing about who signs."""
    ident = create_identity(identity_path())
    write_public_key(public_key_path(), ident)
    public_key_path().write_text("ab" * 32 + "\n")
    loaded = load_identity(identity_path())
    assert loaded.public_key_hex == ident.public_key_hex
    assert verify_signature(ident.public_key_hex, b"m", loaded.sign(b"m"))


def _a_key_under_the_old_name():
    """A valid key file named as it was before the rename; (path, bytes)."""
    new = identity_path()
    made = create_identity(new)
    old = new.with_name("identity.key")
    new.rename(old)
    return old, old.read_bytes(), made


def test_a_key_under_the_old_name_is_not_loaded_and_the_rename_is_spelled_out(xdg):
    old, before, _made = _a_key_under_the_old_name()
    new = identity_path()
    with pytest.raises(IdentityError) as caught:
        load_identity(new)
    message = str(caught.value)
    assert f"mv {old} {new}" in message
    assert "social init" not in message          # it is not a missing identity
    assert old.read_bytes() == before and not new.exists()
    assert before.decode().strip() not in message   # never the key itself


def test_init_beside_a_key_under_the_old_name_is_refused_and_makes_nothing(xdg):
    old, before, _made = _a_key_under_the_old_name()
    new = identity_path()
    with pytest.raises(IdentityError) as caught:
        create_identity(new)
    assert f"mv {old} {new}" in str(caught.value)
    assert old.read_bytes() == before and not new.exists()
    assert sorted(p.name for p in new.parent.iterdir()) == ["identity.key"]


def test_the_rename_command_quotes_a_path_with_a_space(tmp_path):
    folder = tmp_path / "my keys"
    folder.mkdir()
    new = folder / "identity.private.key"
    (folder / "identity.key").write_text("00" * 32 + "\n")
    with pytest.raises(IdentityError) as caught:
        load_identity(new)
    assert f"mv '{folder}/identity.key' '{new}'" in str(caught.value)


def test_once_renamed_by_hand_the_same_key_loads(xdg):
    old, _before, made = _a_key_under_the_old_name()
    old.rename(identity_path())
    assert load_identity(identity_path()).public_key_hex == made.public_key_hex


def test_with_both_names_present_the_new_one_is_the_identity(xdg):
    current = create_identity(identity_path())
    identity_path().with_name("identity.key").write_text("11" * 32 + "\n")
    assert load_identity(identity_path()).public_key_hex == current.public_key_hex


def test_a_file_called_by_another_name_has_no_old_name_to_look_for(tmp_path):
    """The rule is about the config folder's two names, not about any path."""
    (tmp_path / "identity.key").write_text("00" * 32 + "\n")
    assert load_identity(tmp_path / "identity.key").public_key_hex
    with pytest.raises(IdentityError, match="social init"):
        load_identity(tmp_path / "elsewhere.key")
