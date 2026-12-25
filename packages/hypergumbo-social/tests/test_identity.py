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
)
from hypergumbo_social.paths import identity_path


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
