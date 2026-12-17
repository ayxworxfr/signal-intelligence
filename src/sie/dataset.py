"""Dataset isolation helpers.

Production and test data must never share the same database.  Reserved
documentation/test domains are blocked during production ingestion so fixture
files cannot leak into live reports or paid model analysis.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from .errors import ConfigError

DATASET_PRODUCTION = "production"
DATASET_TEST = "test"
VALID_DATASETS = frozenset({DATASET_PRODUCTION, DATASET_TEST})

_RESERVED_HOSTS = frozenset(
    {
        "example.com",
        "example.net",
        "example.org",
        "localhost",
        "127.0.0.1",
        "::1",
    }
)
_RESERVED_SUFFIXES = (
    ".example",
    ".test",
    ".invalid",
    ".localhost",
)
_RESERVED_DOMAIN_SUFFIXES = (
    ".example.com",
    ".example.net",
    ".example.org",
)


def normalize_dataset(value: str | None) -> str:
    """Validate and normalize ``SIE_DATASET``."""
    dataset = (value or DATASET_PRODUCTION).strip().lower()
    if dataset not in VALID_DATASETS:
        allowed = ", ".join(sorted(VALID_DATASETS))
        raise ConfigError(f"SIE_DATASET must be one of: {allowed}, got {value!r}")
    return dataset


def _url_host(url: str | None) -> str | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"//{raw}"
    try:
        host = urlsplit(candidate).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.lower().rstrip(".")


def is_reserved_test_url(url: str | None) -> bool:
    """Return True when URL uses a reserved documentation/test host.

    RFC 2606 reserves ``.example``, ``example.com|net|org``, ``.test``,
    ``.invalid`` and ``localhost`` for examples and tests.  The project's
    fixture CSV uses ``https://jobs.example/jd/...``, so this check catches
    accidental fixture imports without affecting real public sources.
    """
    host = _url_host(url)
    if host is None:
        return False
    if host in _RESERVED_HOSTS:
        return True
    if host.endswith(_RESERVED_SUFFIXES):
        return True
    return any(host.endswith(suffix) for suffix in _RESERVED_DOMAIN_SUFFIXES)


def test_data_blocked_message() -> str:
    return (
        "reserved test-data URL is blocked in production; "
        "use SIE_DATASET=test with a separate test database"
    )
