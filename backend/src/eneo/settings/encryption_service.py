"""Symmetric encryption for tenant API credentials using Fernet (AES-128-CBC + HMAC).

Provides encryption at rest for sensitive credentials stored in database.
Uses versioned format (enc:fernet:v1:) for future-proofing.
"""

from typing import Optional, Protocol, Union

from cryptography.fernet import Fernet, InvalidToken
from typing_extensions import override

from eneo.main.exceptions import EncryptionNotConfiguredException
from eneo.main.logging import get_logger

logger = get_logger(__name__)

# How a masked secret is shown: a mask of one width, then the secret's last
# characters when at least this much of it stays hidden behind the mask.
MASK_WIDTH = 8
MIN_LENGTH_TO_SHOW_ENDING = 12


class EncryptionService:
    """Encrypts/decrypts tenant API credentials using Fernet.

    Format: enc:fernet:v1:<base64-token>
    """

    VERSION_PREFIX = "enc:fernet:v1:"
    MAX_CREDENTIAL_LENGTH = 10240  # 10KB - reasonable limit for API keys
    NOT_CONFIGURED_MESSAGE = (
        "Credential encryption is not configured. Set ENCRYPTION_KEY and restart "
        "the backend."
    )

    class _HasEncryptionKey(Protocol):
        encryption_key: Optional[str]

    def __init__(
        self,
        encryption_key: Optional[
            Union[str, "EncryptionService._HasEncryptionKey"]
        ] = None,
    ):
        """Initialize with optional encryption key or settings wrapper.

        Args:
            encryption_key: Base64-encoded Fernet key (32 bytes) or object exposing
                an ``encryption_key`` attribute (e.g. ``Settings`` instance).
        """
        super().__init__()
        self._fernet: Optional[Fernet] = None

        key_value: Optional[str]
        if hasattr(encryption_key, "encryption_key") and not isinstance(
            encryption_key, str
        ):
            key_value = getattr(encryption_key, "encryption_key", None)
        else:
            key_value = encryption_key  # type: ignore[assignment]

        if isinstance(key_value, str):
            key_value = key_value.strip()

        if not key_value:
            logger.debug("Encryption service initialized without active key")
            return

        try:
            self._fernet = Fernet(key_value.encode())
            logger.debug("Encryption service initialized")
        except Exception as e:
            raise EncryptionNotConfiguredException(
                "Credential encryption is unavailable because ENCRYPTION_KEY is "
                "invalid. Generate a valid Fernet key and restart the backend."
            ) from e

    def is_active(self) -> bool:
        """Check if encryption is enabled."""
        return self._fernet is not None

    @override
    def __repr__(self) -> str:
        """Safe representation for debugging (doesn't expose key material)."""
        return f"<EncryptionService active={self.is_active()}>"

    def encrypt(self, plaintext: str, max_length: Optional[int] = None) -> str:
        """Encrypt plaintext and return versioned token.

        Args:
            plaintext: value to encrypt (API key, OAuth token, ...)
            max_length: maximum allowed plaintext length in bytes. Defaults to
                MAX_CREDENTIAL_LENGTH (sized for API keys). Callers storing larger
                secrets (e.g. OAuth/JWT access tokens, which can exceed 10KB with
                rich claims) must pass a higher limit so encryption does not reject
                a legitimate value.

        Returns:
            Versioned encrypted string: enc:fernet:v1:<ciphertext>

        Raises:
            EncryptionNotConfiguredException: If encryption is not configured
            ValueError: If plaintext is too long
        """
        if not self._fernet:
            raise EncryptionNotConfiguredException(self.NOT_CONFIGURED_MESSAGE)

        if not plaintext:
            raise ValueError("Cannot encrypt empty string")

        effective_max = (
            max_length if max_length is not None else self.MAX_CREDENTIAL_LENGTH
        )
        if len(plaintext) > effective_max:
            raise ValueError(
                f"Credential too long ({len(plaintext)} bytes). "
                f"Maximum allowed: {effective_max} bytes"
            )

        encrypted_bytes = self._fernet.encrypt(plaintext.encode())
        ciphertext = encrypted_bytes.decode()
        return f"{self.VERSION_PREFIX}{ciphertext}"

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt versioned token or pass through plaintext.

        Args:
            ciphertext: Either versioned token or legacy plaintext

        Returns:
            Decrypted plaintext API key

        Raises:
            EncryptionNotConfiguredException: If encrypted data exists but
                encryption is not configured
            ValueError: If decryption fails, the version is unsupported, or
                plaintext is provided when encryption is required
        """
        if not ciphertext:
            raise ValueError("Cannot decrypt empty string")

        # Detect encrypted format
        if not ciphertext.startswith("enc:"):
            if self._fernet:
                # Security: Reject plaintext credentials when encryption is active
                # This prevents corrupted/tampered credentials from bypassing encryption
                raise ValueError(
                    "Plaintext credential rejected: encryption is enabled. "
                    "All credentials must be encrypted with proper 'enc:' prefix."
                )

            logger.info("Decrypting legacy plaintext credential")
            return ciphertext

        # Parse versioned format: enc:fernet:v1:<token>
        parts = ciphertext.split(":", 3)
        if len(parts) != 4:
            raise ValueError(f"Invalid encrypted format: {ciphertext[:30]}...")

        _scheme, algorithm, version, token = parts

        if algorithm != "fernet" or version != "v1":
            raise ValueError(
                f"Unsupported encryption: {algorithm}:{version}. "
                f"Only fernet:v1 is supported."
            )

        if not self._fernet:
            raise EncryptionNotConfiguredException(self.NOT_CONFIGURED_MESSAGE)

        plaintext = self._authenticated_plaintext(token)
        if plaintext is None:
            logger.error("Decryption failed: invalid token or wrong encryption key")
            raise ValueError("Decryption failed: invalid token or wrong encryption key")
        return plaintext

    def is_encrypted(self, value: str) -> bool:
        """Check if value is encrypted with versioned format."""
        return value.startswith(self.VERSION_PREFIX) if value else False

    def can_decrypt(self, value: str) -> bool:
        """Whether the active key authenticates this value as its own ciphertext.

        Verification without side effects: unlike `decrypt` this neither logs
        nor raises, so a caller checking a whole estate of stored credentials
        produces no diagnostic record per invalid value. `decrypt` keeps its
        logging, because callers that mask a credential swallow its failure and
        that log is their only visibility.
        """
        if not value or not self.is_encrypted(value):
            return False
        parts = value.split(":", 3)
        if len(parts) != 4:
            return False
        _scheme, algorithm, version, token = parts
        if algorithm != "fernet" or version != "v1":
            return False
        return self._authenticated_plaintext(token) is not None

    def _authenticated_plaintext(self, token: str) -> str | None:
        """Decrypt one Fernet token, or None when it does not authenticate.

        A token can be cryptographically authentic and still not hold a
        credential this service can return: anything written by another
        producer may not decode as UTF-8. That is a failure to recover the
        plaintext, not a different kind of event, so it is reported the same
        way — `decrypt` raises its documented ValueError and `can_decrypt`
        answers False.
        """
        if not self._fernet:
            return None
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except (InvalidToken, UnicodeDecodeError):
            return None

    @staticmethod
    def mask_secret(secret: str, visible_chars: int = 4) -> str:
        """Mask a secret for display purposes.

        The mask has the same width for every secret, so it does not tell how
        long the secret is. A secret too short to spare its ending shows none
        of it.

        Args:
            secret: The secret to mask
            visible_chars: Number of characters to show at the end

        Returns:
            Masked secret (e.g., "********1234")
        """
        if not secret:
            return ""

        mask = "*" * MASK_WIDTH
        if len(secret) < MIN_LENGTH_TO_SHOW_ENDING:
            return mask

        return mask + secret[-visible_chars:]
