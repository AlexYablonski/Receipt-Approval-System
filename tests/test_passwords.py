"""Password hashing (app/services/passwords.py). Most of the strength comes from the argon2-cffi
library; these tests cover what is ours: the round trip, failing closed and the empty-password rule."""

import pytest

from app.services.passwords import hash_password, verify_password


def test_the_right_password_verifies():
    assert verify_password(hash_password("correct horse"), "correct horse") is True


def test_a_wrong_password_does_not_verify():
    assert verify_password(hash_password("correct horse"), "wrong horse") is False


def test_the_same_password_gives_a_different_hash_each_time():
    # A random salt per hash: two users with the same password do not get the same stored value.
    assert hash_password("correct horse") != hash_password("correct horse")


def test_the_hash_does_not_contain_the_password():
    assert "correct horse" not in hash_password("correct horse")


def test_a_password_is_not_trimmed():
    stored = hash_password("  secret ")
    assert verify_password(stored, "  secret ") is True
    assert verify_password(stored, "secret") is False


@pytest.mark.parametrize("stored", ["", "garbage", "not-a-real-hash", "$argon2id$v=19$m=1"])
def test_a_malformed_stored_hash_fails_closed(stored):
    # A bad row must mean "login refused", never an exception and never "let in".
    assert verify_password(stored, "anything") is False


def test_a_truncated_stored_hash_fails_closed():
    assert verify_password(hash_password("correct horse")[:-5], "correct horse") is False


def test_an_empty_password_cannot_be_hashed():
    with pytest.raises(ValueError):
        hash_password("")
