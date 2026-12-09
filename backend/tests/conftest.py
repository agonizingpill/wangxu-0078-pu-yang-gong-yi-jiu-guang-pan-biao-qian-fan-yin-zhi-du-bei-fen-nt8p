"""Pytest fixtures for the quota settlement suite.

Tests run against a real PostgreSQL (the same SQL dialect the app ships with).
Environment variables already present (e.g. inside the compose backend container)
win; otherwise a local throwaway cluster on 127.0.0.1:18157 is assumed.
"""
import os
from hashlib import sha256

# Must be set before core.config is imported.
os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:18157/wangxu")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0078")
os.environ.setdefault("JWT_SECRET", "pytest-local-secret-key-at-least-32-chars-0123456789")
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from core.passwords import encode_password  # noqa: E402

BUSINESS_TABLES = [
    "settlement_closings",
    "quota_charge_occurrences",
    "quota_charges",
    "checkout_order_lines",
    "checkout_orders",
    "quota_month_titles",
    "quota_months",
    "donor_works",
    "film_catalog_titles",
    "archive_manifests",
    "immutable_readbacks",
    "reverse_side_witnesses",
    "label_predictions",
    "label_inspections",
    "disc_accessions",
    "audit_events",
    "jobs",
    "users",
]

TEST_USERS = {
    "tadmin": "admin",
    "toperator": "operator",
    "tviewer": "viewer",
}
TEST_PASSWORD = "test-password-123"


@pytest.fixture(scope="session", autouse=True)
def _migrated():
    migrate()
    yield


@pytest.fixture
def clean_db():
    """Truncate business tables and recreate the three test users.

    Opt-in (not autouse) so that other test modules sharing this directory are
    never reset by the agent's own suite. The settlement test module requests
    it via ``pytestmark = pytest.mark.usefixtures("clean_db")``.
    """
    with transaction() as conn:
        conn.execute("TRUNCATE " + ", ".join(BUSINESS_TABLES) + " RESTART IDENTITY CASCADE")
        for username, role in TEST_USERS.items():
            conn.execute(
                "INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
                (username, encode_password(TEST_PASSWORD), role),
            )
    yield


@pytest.fixture
def actor():
    return {"username": "toperator", "role": "operator", "id": 2}


def digest_for(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def make_evidence(conn, *, tag: str, content: str | None = None, license: str = "authorised",
                   score: float = 0.05, margin: float = 0.12, orientation: str = "face",
                   ring: str | None = None, receipt: str | None = None) -> dict:
    """Insert one complete per-copy evidence chain and its released manifest.

    Returns the key codes (manifest/accession/ring/readback/receipt/digest).
    Identical ``content`` values produce identical read-back digests, which is
    the dedup signal for multiple physical copies of the same film.
    """
    accession = f"DISC-{tag}"
    inspection = f"INS-{tag}"
    readback = f"RB-{tag}"
    manifest = f"MAN-{tag}"
    ring_no = ring or f"RING-{tag}"
    receipt_no = receipt or f"RCPT-{tag}"
    observed = digest_for(content if content is not None else f"content:{tag}")
    prototype = f"{(int(sha256(tag.encode()).hexdigest()[:16], 16)):016x}"
    landmarks = [0.12, 0.42, 0.75, 0.88, 0.56, 0.17]

    conn.execute(
        "INSERT INTO disc_accessions(code,title,physical_ring,license,declared_digest,"
        "prototype_hex,radial_landmarks) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (accession, f"测试片 {tag}", ring_no, license, observed, prototype, Jsonb(landmarks)),
    )
    conn.execute(
        "INSERT INTO label_inspections(code,accession_code,label_hex,radii,optical_ref,collected_by) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (inspection, accession, prototype, Jsonb(landmarks), f"OPT-{tag}", "toperator"),
    )
    conn.execute(
        "INSERT INTO label_predictions(inspection_code,nearest_accession,orientation,score,margin,"
        "candidates,reference_digest) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (inspection, accession, orientation, score, margin, Jsonb([{"code": accession}]),
         digest_for(f"ref:{tag}")),
    )
    conn.execute(
        "INSERT INTO reverse_side_witnesses(inspection_code,physical_ring,photo_ref,witnessed_by) "
        "VALUES (%s,%s,%s,%s)",
        (inspection, ring_no, f"PHOTO-{tag}", "toperator"),
    )
    conn.execute(
        "INSERT INTO immutable_readbacks(code,inspection_code,expected_sha,observed_sha,"
        "device_receipt,recorded_by) VALUES (%s,%s,%s,%s,%s,%s)",
        (readback, inspection, observed, observed, receipt_no, "toperator"),
    )
    evidence = {
        "accession": accession,
        "physical_ring": ring_no,
        "side_photo": f"PHOTO-{tag}",
        "observed_sha": observed,
        "read_only_receipt": receipt_no,
        "orientation": orientation,
    }
    conn.execute(
        "INSERT INTO archive_manifests(code,accession_code,readback_code,manifest_sha,"
        "evidence,released_by) VALUES (%s,%s,%s,%s,%s,%s)",
        (manifest, accession, readback, digest_for(f"manifest:{tag}"), Jsonb(evidence), "tadmin"),
    )
    return {
        "manifest_code": manifest,
        "accession_code": accession,
        "inspection_code": inspection,
        "readback_code": readback,
        "physical_ring": ring_no,
        "device_receipt": receipt_no,
        "observed_sha": observed,
    }


@pytest.fixture
def evidence_factory(clean_db):
    def _factory(tag, **kwargs):
        with transaction() as conn:
            return make_evidence(conn, tag=tag, **kwargs)
    return _factory


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from main import app
    return TestClient(app)


@pytest.fixture
def auth_headers(clean_db):
    """Mint a JWT for one of the cleanup-created test users."""
    from core.access import issue

    def _headers(username: str = "toperator") -> dict:
        with transaction() as conn:
            user = conn.execute(
                "SELECT id, username, role FROM users WHERE username=%s", (username,)
            ).fetchone()
        return {"Authorization": f"Bearer {issue(user)}"}
    return _headers
