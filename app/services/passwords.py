"""Password hashing with Argon2id (through the argon2-cffi library).

We never store a password, only its hash. The library picks a random salt for every hash, uses
Argon2id with its recommended default cost settings, and writes the settings and salt into the
hash string itself, so verify() needs nothing else.
"""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("A password must not be empty.")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """True only if the password matches. Anything wrong with the stored hash (garbage, truncated,
    a different format) also gives False and never an exception, so a bad row cannot let anyone in."""
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        # VerificationError covers a wrong password (VerifyMismatchError is a subclass).
        return False
