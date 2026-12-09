"""Acceptance tests for the fund monthly quota settlement feature.

Covers: per-copy ring/label/receipt evidence, catalog attribution, identical
read-back summary dedup, idempotent retry/resubmit, late records landing in the
original month, append-only closing versions, quota gating, the pinned
fund-summary restoration policy, RBAC and the 300-order latency target.
"""
from datetime import datetime, timezone
from hashlib import sha256

import pytest
from psycopg.types.json import Jsonb

from core.db import transaction
from core.errors import DomainError
from domain import settlement
from domain.quota_policy import RESTORATION_POLICY

# Every test in this module gets the isolated, truncated database fixture.
pytestmark = pytest.mark.usefixtures("clean_db")


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def catalog(conn, code="CAT-A", title="测试片目A", summary=None):
    settlement.create_catalog_title(
        conn,
        settlement.CatalogTitleInput(
            code=code, title=title,
            fund_summary_sha=summary or digest(f"fund:{code}"),
        ),
    )
    return code


def donor_work(conn, code="DW-R", catalog_code="CAT-R", summary=None):
    return settlement.create_donor_work(
        conn,
        settlement.DonorWorkInput(
            code=code, donor="捐赠方社", title="修复版作品",
            work_summary_sha=summary or digest(f"donor:{code}"), catalog_code=catalog_code,
        ),
    )


def order_form(code="ORD-1", month="2026-07", key="idem-key-0001", lines=None,
               source_record_id=None, received_at=None, source="entry"):
    return settlement.CheckoutOrderInput(
        code=code, period_month=month, idempotency_key=key,
        source_record_id=source_record_id, source=source, received_at=received_at,
        lines=lines or [],
    )


def line(manifest, catalog_code="CAT-A", **kw):
    return settlement.OrderLineInput(manifest_code=manifest, catalog_code=catalog_code, **kw)


def reconcile_ok(conn, code="ORD-1", actor="toperator"):
    return settlement.reconcile(conn, code, {"username": actor})


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
def test_restoration_policy_is_pinned_to_fund_summary():
    # The task requires one convention carried through to closing; it must not
    # be a per-request switch.
    assert RESTORATION_POLICY == "fund_summary"
    with transaction() as conn:
        month = settlement.upsert_month(
            conn, "2026-12", settlement.QuotaMonthInput(quota_units=1000))
        assert month["policy"] == "fund_summary"


# --------------------------------------------------------------------------- #
# Headline scenario: 3 physical copies (2 identical content) + restoration
# --------------------------------------------------------------------------- #
def test_each_copy_keeps_own_evidence_and_identical_summary_counts_once(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A", "同片A")
        catalog(conn, "CAT-R", "修复母片R", summary=digest("fund:CAT-R"))
        donor_work(conn, "DW-R", "CAT-R")

        # Two physical copies fed the same content string -> same read-back digest.
        copy1 = evidence_factory("C1", content="same-film-content")
        assert copy1["observed_sha"] == digest("same-film-content")
        copy2 = evidence_factory("C2", content="same-film-content")
        restored = evidence_factory("CR", content="restored-content")

        form = order_form(lines=[
            line(copy1["manifest_code"], "CAT-A"),
            line(copy2["manifest_code"], "CAT-A"),
            line(restored["manifest_code"], "CAT-R", donor_work_code="DW-R", restored=True),
        ])
        detail, created = settlement.create_order(conn, form, {"username": "toperator"})
        assert created is True
        assert len(detail["lines"]) == 3

        outcome = reconcile_ok(conn)
        report = outcome["report"]

        # Two same-summary copies under CAT-A merge to one charge; the restored
        # version has its own summary and stays under the fund title CAT-R.
        assert report["line_count"] == 3
        assert report["distinct_charges"] == 2
        assert report["collapsed_copies_in_order"] == 1

        month = settlement.month_report(conn, "2026-07")
        assert month["copy_lines"] == 3
        assert month["charged_units"] == 2
        assert month["dedup_saved_units"] == 1
        by_cat = {row["catalog_code"]: row for row in month["by_catalog"]}
        assert by_cat["CAT-A"]["charged_units"] == 1
        assert by_cat["CAT-A"]["copy_lines"] == 2
        assert by_cat["CAT-R"]["charged_units"] == 1
        assert by_cat["CAT-R"]["has_restored"] is True

        # Every line still carries its own ring / label / read-only receipt.
        for lr, ev in zip(report["lines"], detail["lines"]):
            assert lr["physical_ring"]
            assert lr["label"]["label_hex"] and lr["label"]["optical_ref"]
            assert lr["read_only_receipt"]["device_receipt"]
            assert lr["attribution_basis"] == "fund_summary"
        rings = {lr["physical_ring"] for lr in report["lines"]}
        receipts = {lr["read_only_receipt"]["device_receipt"] for lr in report["lines"]}
        assert len(rings) == 3 and len(receipts) == 3

        # The merged charge records both physical copies in its evidence trail.
        merged = next(c for c in report["charges"] if c["catalog_code"] == "CAT-A")
        assert merged["copies_in_order"] == 2
        assert merged["total_copy_count"] == 2
        assert len(merged["manifest_codes"]) == 2


def test_same_summary_copies_across_orders_count_one_quota(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        c1 = evidence_factory("X1", content="shared")
        c2 = evidence_factory("X2", content="shared")

        f1 = order_form(code="ORD-A", key="k-a", lines=[line(c1["manifest_code"], "CAT-A")])
        settlement.create_order(conn, f1, {"username": "toperator"})
        reconcile_ok(conn, "ORD-A")

        f2 = order_form(code="ORD-B", key="k-b", lines=[line(c2["manifest_code"], "CAT-A")])
        settlement.create_order(conn, f2, {"username": "toperator"})
        reconcile_ok(conn, "ORD-B")

        charges = conn.execute(
            "SELECT charge_key, copy_count FROM quota_charges WHERE period_month='2026-07'"
        ).fetchall()
        assert len(charges) == 1
        assert charges[0]["copy_count"] == 2
        report = settlement.month_report(conn, "2026-07")
        assert report["charged_units"] == 1
        assert report["copy_lines"] == 2
        assert report["dedup_saved_units"] == 1


# --------------------------------------------------------------------------- #
# Idempotency / retries / supplements
# --------------------------------------------------------------------------- #
def test_order_submission_replay_is_idempotent(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        c1 = evidence_factory("I1", content="c1")
        form = order_form(key="idem-replay-1", lines=[line(c1["manifest_code"], "CAT-A")])

        d1, created1 = settlement.create_order(conn, form, {"username": "toperator"})
        d2, created2 = settlement.create_order(conn, form, {"username": "toperator"})
        assert created1 is True and created2 is False
        assert d1["order"]["code"] == d2["order"]["code"] == "ORD-1"

        n_lines = conn.execute("SELECT count(*) c FROM checkout_order_lines").fetchone()["c"]
        assert n_lines == 1

        r1 = reconcile_ok(conn)
        r2 = reconcile_ok(conn)
        assert r1["replayed"] is False
        assert r2["replayed"] is True

        occ = conn.execute("SELECT count(*) c FROM quota_charge_occurrences").fetchone()["c"]
        charge = conn.execute("SELECT copy_count FROM quota_charges").fetchone()
        assert occ == 1 and charge["copy_count"] == 1


def test_idempotency_key_reused_with_different_payload_is_conflict(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        c1 = evidence_factory("J1", content="j1")
        c2 = evidence_factory("J2", content="j2")
        f1 = order_form(key="same-key", lines=[line(c1["manifest_code"], "CAT-A")])
        f2 = order_form(code="ORD-2", key="same-key", lines=[line(c2["manifest_code"], "CAT-A")])
        settlement.create_order(conn, f1, {"username": "toperator"})
        with pytest.raises(DomainError) as exc:
            settlement.create_order(conn, f2, {"username": "toperator"})
        assert exc.value.status == 409


def test_external_source_record_reimport_does_not_duplicate(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        c1 = evidence_factory("S1", content="s1")
        f1 = order_form(code="ORD-S1", key="k-s1", source_record_id="REC-2026-11-001",
                        month="2026-11", lines=[line(c1["manifest_code"], "CAT-A")])
        settlement.create_order(conn, f1, {"username": "toperator"})

        # Late re-import of the same reconciliation record, new order code/key.
        f2 = order_form(code="ORD-S2", key="k-s2", source_record_id="REC-2026-11-001",
                        month="2026-11", source="reconciliation",
                        received_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
                        lines=[line(c1["manifest_code"], "CAT-A")])
        detail, created = settlement.create_order(conn, f2, {"username": "toperator"})
        assert created is False
        assert detail["order"]["code"] == "ORD-S1"
        assert conn.execute("SELECT count(*) c FROM checkout_orders").fetchone()["c"] == 1


# --------------------------------------------------------------------------- #
# Late records belong to the original month; closings are append-only
# --------------------------------------------------------------------------- #
def test_late_record_attributed_to_original_month_and_closing_versions_preserved(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        c1 = evidence_factory("L1", content="late-d1")
        c2 = evidence_factory("L2", content="late-d2")

        on_time = order_form(
            code="ORD-L1", month="2026-11", key="k-l1",
            received_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
            lines=[line(c1["manifest_code"], "CAT-A")],
        )
        settlement.create_order(conn, on_time, {"username": "toperator"})
        reconcile_ok(conn, "ORD-L1")
        v1 = settlement.close_month(conn, "2026-11", "tadmin", note="11月首次结账")
        assert v1["version"] == 1 and v1["charged_units"] == 1
        basis_v1 = v1["basis_sha"]

        # A late reconciliation arrives in December but belongs to November.
        late = order_form(
            code="ORD-L2", month="2026-11", key="k-l2", source="reconciliation",
            received_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
            lines=[line(c2["manifest_code"], "CAT-A")],
        )
        settlement.create_order(conn, late, {"username": "toperator"})
        out = reconcile_ok(conn, "ORD-L2")
        assert out["report"]["period_month"] == "2026-11"

        nov = settlement.month_report(conn, "2026-11")
        assert nov["charged_units"] == 2
        assert nov["late_order_count"] == 1
        assert nov["status"] == "closed"  # closing does not block late evidence

        dec_month = settlement.ensure_month(conn, "2026-12")
        dec = settlement.month_report(conn, "2026-12")
        assert dec["charged_units"] == 0 and dec["order_count"] == 0
        assert dec_month["period_month"] == "2026-12"

        # The occurrence is physically keyed to the original month.
        row = conn.execute(
            "SELECT period_month FROM quota_charge_occurrences WHERE order_code='ORD-L2'"
        ).fetchone()
        assert row["period_month"] == "2026-11"

        v2 = settlement.close_month(conn, "2026-11", "tadmin", note="晚到核对补入后再结")
        assert v2["version"] == 2 and v2["charged_units"] == 2
        assert v2["basis_sha"] != basis_v1

        closings = settlement.list_closings(conn, "2026-11")
        assert [c["version"] for c in closings] == [1, 2]
        old = settlement.get_closing(conn, "2026-11", 1)
        # The first certificate's reported basis was never overwritten.
        assert old["charged_units"] == 1
        assert old["report"]["charged_units"] == 1
        assert old["note"] == "11月首次结账"
        assert settlement.get_closing(conn, "2026-11", 2)["report"]["charged_units"] == 2


# --------------------------------------------------------------------------- #
# Quota gate
# --------------------------------------------------------------------------- #
def test_quota_gate_blocks_overrun_then_allows_after_config(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-Q")
        cs = [evidence_factory(f"Q{i}", content=f"q-content-{i}") for i in range(3)]
        settlement.upsert_month(conn, "2026-08",
                                settlement.QuotaMonthInput(quota_units=2, titles=[]))
        form = order_form(month="2026-08", key="k-q", lines=[
            line(cs[0]["manifest_code"], "CAT-Q"),
            line(cs[1]["manifest_code"], "CAT-Q"),
            line(cs[2]["manifest_code"], "CAT-Q"),
        ])
        settlement.create_order(conn, form, {"username": "toperator"})
        with pytest.raises(settlement.DomainError) as exc:
            reconcile_ok(conn)
        assert exc.value.status == 409
        # Rolled back: order stays registered, nothing occupied.
        assert conn.execute("SELECT status FROM checkout_orders WHERE code='ORD-1'").fetchone()["status"] == "registered"
        assert conn.execute("SELECT count(*) c FROM quota_charges").fetchone()["c"] == 0
        assert conn.execute("SELECT count(*) c FROM quota_charge_occurrences").fetchone()["c"] == 0

        settlement.upsert_month(conn, "2026-08",
                                settlement.QuotaMonthInput(quota_units=10, titles=[]))
        out = reconcile_ok(conn)
        assert out["report"]["distinct_charges"] == 3


def test_duplicate_copies_at_cap_do_not_consume_new_quota(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-C")
        c1 = evidence_factory("D1", content="dup")
        c2 = evidence_factory("D2", content="dup")
        c3 = evidence_factory("D3", content="dup")
        settlement.upsert_month(conn, "2026-09", settlement.QuotaMonthInput(quota_units=1))

        f1 = order_form(code="ORD-D1", month="2026-09", key="k-d1",
                        lines=[line(c1["manifest_code"], "CAT-C")])
        settlement.create_order(conn, f1, {"username": "toperator"})
        reconcile_ok(conn, "ORD-D1")

        # Two more physical copies with the SAME summary: zero new occupancy.
        f2 = order_form(code="ORD-D2", month="2026-09", key="k-d2", lines=[
            line(c2["manifest_code"], "CAT-C"), line(c3["manifest_code"], "CAT-C")])
        settlement.create_order(conn, f2, {"username": "toperator"})
        out = reconcile_ok(conn, "ORD-D2")
        assert out["report"]["new_charges"] == 0
        assert out["report"]["distinct_charges"] == 1

        charges = conn.execute("SELECT copy_count FROM quota_charges").fetchall()
        assert len(charges) == 1 and charges[0]["copy_count"] == 3
        report = settlement.month_report(conn, "2026-09")
        assert report["charged_units"] == 1 and report["over_quota"] is False


# --------------------------------------------------------------------------- #
# Evidence validation
# --------------------------------------------------------------------------- #
def test_line_without_complete_chain_is_rejected(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-A")
        good = evidence_factory("G1", content="good")
        settlement.create_order(
            conn, order_form(key="k-good", lines=[line(good["manifest_code"], "CAT-A")]),
            {"username": "toperator"},
        )
        # A manifest code that does not exist (no chain at all).
        bad = order_form(code="ORD-BAD", key="k-bad", lines=[line("MAN-NOPE", "CAT-A")])
        with pytest.raises(settlement.DomainError) as exc:
            settlement.create_order(conn, bad, {"username": "toperator"})
        assert exc.value.status == 409


def test_restored_line_attributed_to_mismatched_fund_title_rejected(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-R")
        catalog(conn, "CAT-OTHER")
        donor_work(conn, "DW-R", "CAT-R")
        r = evidence_factory("RR", content="rest")
        form = order_form(key="k-rest-bad", lines=[
            line(r["manifest_code"], "CAT-OTHER", donor_work_code="DW-R", restored=True)])
        with pytest.raises(settlement.DomainError) as exc:
            settlement.create_order(conn, form, {"username": "toperator"})
        assert exc.value.status == 409
        assert "基金摘要" in exc.value.detail


def test_restricted_disc_cannot_be_settled(evidence_factory):
    with transaction() as conn:
        catalog(conn, "CAT-X")
        restricted = evidence_factory("RX", content="rx", license="restricted")
        form = order_form(key="k-rx", lines=[line(restricted["manifest_code"], "CAT-X")])
        with pytest.raises(settlement.DomainError) as exc:
            settlement.create_order(conn, form, {"username": "toperator"})
        assert exc.value.status == 409


# --------------------------------------------------------------------------- #
# HTTP / RBAC
# --------------------------------------------------------------------------- #
def test_http_rbac_and_login(client, auth_headers, evidence_factory):
    # Real login path with the seeded test user.
    login = client.post("/auth/login", json={"username": "tadmin", "password": "test-password-123"})
    assert login.status_code == 200
    admin_token = login.json()["access_token"]
    admin_h = {"Authorization": f"Bearer {admin_token}"}

    viewer_h = auth_headers("tviewer")
    op_h = auth_headers("toperator")

    assert client.get("/catalog-titles", headers=viewer_h).status_code == 200
    assert client.post("/catalog-titles", headers=viewer_h, json={
        "code": "CAT-HTTP", "title": "HTTP片目", "fund_summary_sha": digest("CAT-HTTP")}).status_code == 403
    assert client.post("/catalog-titles", headers=op_h, json={
        "code": "CAT-HTTP", "title": "HTTP片目", "fund_summary_sha": digest("CAT-HTTP")}).status_code == 403
    created = client.post("/catalog-titles", headers=admin_h, json={
        "code": "CAT-HTTP", "title": "HTTP片目", "fund_summary_sha": digest("CAT-HTTP")})
    assert created.status_code == 201

    ev = evidence_factory("H1", content="http-content")
    payload = {
        "code": "ORD-HTTP-1", "period_month": "2026-05",
        "idempotency_key": "http-idem-1",
        "lines": [{"manifest_code": ev["manifest_code"], "catalog_code": "CAT-HTTP"}],
    }
    assert client.post("/checkout-orders", headers=viewer_h, json=payload).status_code == 403
    r = client.post("/checkout-orders", headers=op_h, json=payload)
    assert r.status_code == 201, r.text
    # Replay returns 200 and the same order.
    r2 = client.post("/checkout-orders", headers=op_h, json=payload)
    assert r2.status_code == 200
    assert r2.json()["order"]["code"] == "ORD-HTTP-1"

    rec = client.post("/checkout-orders/ORD-HTTP-1/reconcile", headers=op_h)
    assert rec.status_code == 200, rec.text
    assert rec.json()["report"]["distinct_charges"] == 1

    # Admin closes the month; viewer can read closings.
    close = client.post("/quota/months/2026-05/close", headers=admin_h, json={"note": "http结账"})
    assert close.status_code == 201, close.text
    assert close.json()["version"] == 1
    assert client.get("/quota/months/2026-05/closings", headers=viewer_h).status_code == 200
    report = client.get("/quota/months/2026-05", headers=viewer_h).json()
    assert report["charged_units"] == 1


def test_batch_reconcile_endpoint_isolates_failures(client, auth_headers, evidence_factory):
    op_h = auth_headers("toperator")
    with transaction() as conn:
        settlement.create_catalog_title(conn, settlement.CatalogTitleInput(
            code="CAT-B", title="批处理", fund_summary_sha=digest("CAT-B")))
    e1 = evidence_factory("B1", content="b1")
    e2 = evidence_factory("B2", content="b2")
    for code, key, man in [("ORD-B1", "kb1", e1["manifest_code"]),
                           ("ORD-B2", "kb2", e2["manifest_code"])]:
        payload = {"code": code, "period_month": "2026-04", "idempotency_key": key,
                   "lines": [{"manifest_code": man, "catalog_code": "CAT-B"}]}
        r = client.post("/checkout-orders", headers=op_h, json=payload)
        assert r.status_code == 201, r.text

    r = client.post("/checkout-orders/reconcile-batch", headers=op_h,
                     json={"codes": ["ORD-B1", "ORD-B2", "ORD-MISSING"]})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3 and body["succeeded"] == 2 and body["failed"] == 1
    assert body["p90_reconcile_ms"] is not None and body["p90_reconcile_ms"] < 2500
    assert any(item["code"] == "ORD-MISSING" and item["ok"] is False for item in body["results"])


# --------------------------------------------------------------------------- #
# Performance: 300 checkout reconciliations, 90% within 2.5s
# --------------------------------------------------------------------------- #
@pytest.mark.perf
def test_three_hundred_reconciliations_p90_under_2_5s(client, auth_headers):
    n = 300
    op_h = auth_headers("toperator")
    with transaction() as conn:
        settlement.create_catalog_title(conn, settlement.CatalogTitleInput(
            code="CAT-PERF", title="压测片目", fund_summary_sha=digest("perf-fund")))
        settlement.upsert_month(conn, "2026-06",
                                settlement.QuotaMonthInput(quota_units=1_000_000, titles=[]))
        # Bulk-build 300 independent evidence chains.
        rows = {t: [] for t in (
            "disc_accessions", "label_inspections", "label_predictions",
            "reverse_side_witnesses", "immutable_readbacks", "archive_manifests")}
        for i in range(n):
            tag = f"P{i:04d}"
            digest_i = digest(f"perf-content-{i}")
            proto = f"{i % 256:02x}" * 8
            marks = Jsonb([0.1 + (i % 5) * 0.05, 0.4, 0.7, 0.8, 0.5, 0.2])
            rows["disc_accessions"].append(
                (f"DISC-{tag}", f"压测盘{i}", f"RING-{tag}", "authorised", digest_i, proto, marks))
            rows["label_inspections"].append(
                (f"INS-{tag}", f"DISC-{tag}", proto, marks, f"OPT-{tag}", "toperator"))
            rows["label_predictions"].append(
                (f"INS-{tag}", f"DISC-{tag}", "face", 0.05, 0.12, Jsonb([]), digest(f"ref-{i}")))
            rows["reverse_side_witnesses"].append(
                (f"INS-{tag}", f"RING-{tag}", f"PHOTO-{tag}", "toperator"))
            rows["immutable_readbacks"].append(
                (f"RB-{tag}", f"INS-{tag}", digest_i, digest_i, f"RCPT-{tag}", "toperator"))
            ev = Jsonb({"physical_ring": f"RING-{tag}", "read_only_receipt": f"RCPT-{tag}"})
            rows["archive_manifests"].append(
                (f"MAN-{tag}", f"DISC-{tag}", f"RB-{tag}", digest(f"man-{i}"), ev, "tadmin"))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO disc_accessions VALUES (%s,%s,%s,%s,%s,%s,%s)",
                rows["disc_accessions"])
            cur.executemany(
                "INSERT INTO label_inspections VALUES (%s,%s,%s,%s,%s,%s)",
                rows["label_inspections"])
            cur.executemany(
                "INSERT INTO label_predictions VALUES (%s,%s,%s,%s,%s,%s,%s)",
                rows["label_predictions"])
            cur.executemany(
                "INSERT INTO reverse_side_witnesses VALUES (%s,%s,%s,%s)",
                rows["reverse_side_witnesses"])
            cur.executemany(
                "INSERT INTO immutable_readbacks VALUES (%s,%s,%s,%s,%s,%s)",
                rows["immutable_readbacks"])
            cur.executemany(
                "INSERT INTO archive_manifests VALUES (%s,%s,%s,%s,%s,%s)",
                rows["archive_manifests"])

    # Create the 300 orders through the real HTTP entry (also exercises auth).
    for i in range(n):
        tag = f"P{i:04d}"
        payload = {
            "code": f"ORD-{tag}", "period_month": "2026-06",
            "idempotency_key": f"perf-idem-{i:04d}",
            "lines": [{"manifest_code": f"MAN-{tag}", "catalog_code": "CAT-PERF"}],
        }
        r = client.post("/checkout-orders", headers=op_h, json=payload)
        assert r.status_code == 201, r.text

    # Time the 300 reconciliations as individual 签单核对 calls.
    import time
    durations = []
    for i in range(n):
        code = f"ORD-P{i:04d}"
        started = time.perf_counter()
        r = client.post(f"/checkout-orders/{code}/reconcile", headers=op_h)
        durations.append((time.perf_counter() - started) * 1000)
        assert r.status_code == 200, r.text
        assert r.json()["report"]["distinct_charges"] == 1

    durations_sorted = sorted(durations)
    p90 = durations_sorted[int(0.9 * n) - 1]
    within = sum(1 for ms in durations if ms <= 2500)
    print(f"\n[perf] n={n} p50={durations_sorted[n // 2]:.1f}ms "
          f"p90={p90:.1f}ms max={durations_sorted[-1]:.1f}ms within2.5s={within}/{n}")
    assert within >= int(0.9 * n)
    assert p90 <= 2500.0
    # All 300 distinct summaries occupy exactly 300 quota units.
    with transaction() as conn:
        assert conn.execute(
            "SELECT count(*) c FROM quota_charges WHERE period_month='2026-06'").fetchone()["c"] == n
