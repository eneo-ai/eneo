"""How a stored secret is shown to the administrator who manages it."""

import pytest

from eneo.settings.encryption_service import EncryptionService


@pytest.mark.parametrize(
    "secret",
    ["sk-0123456789abcdef-tail", "k" * 69 + "tail", "12345678tail"],
)
def test_mask_has_one_width_whatever_the_secret_length(secret):
    assert EncryptionService.mask_secret(secret) == "********tail"


@pytest.mark.parametrize("secret", ["a", "abcd", "short-token"])
def test_short_secret_shows_none_of_itself(secret):
    assert EncryptionService.mask_secret(secret) == "********"


def test_no_secret_is_an_empty_mask():
    assert EncryptionService.mask_secret("") == ""
