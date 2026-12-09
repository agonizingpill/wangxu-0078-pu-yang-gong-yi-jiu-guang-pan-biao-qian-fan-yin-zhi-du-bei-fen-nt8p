"""Monthly fund catalog-quota settlement entered from the archive checkout orders.

Flow
----
1. Fund master data: ``film_catalog_titles`` (基金片目/基金摘要) and
   ``donor_works`` (捐赠方作品, incl. restored versions).
2. Monthly quota sheet: ``quota_months`` + ``quota_month_titles`` (片目单).
3. ``checkout_orders`` / ``checkout_order_lines``: one 签单清单; every line binds
   its own released ``archive_manifests`` row, which is the unique receipt tying
   one physical copy to its 盘环 (physical ring), 标签 (optical label evidence)
   and 只读回执 (read-only device receipt + exact read-back digest).
4. ``reconcile`` verifies the evidence chain and occupies quota through the
   append-only occurrence ledger and the deduped ``quota_charges`` summary.
   Occupancy key is ``(period_month, catalog_code, observed_sha)``: copies with
   the same read-back summary merge into one 片目 quota unit.
5. ``close_month`` appends an immutable, versioned closing certificate that
   snapshots the month's reported basis. Late reconciliations keep their
   original ``period_month`` and produce a new closing version; retries and
   re-submissions are idempotent and never add occupancy twice.

The restored-version attribution convention lives in :mod:`domain.quota_policy`
and is pinned to the fund-summary basis for the whole closing cycle.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Annotated, Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.catalog import Hash64, Ref
from domain.quota_policy import FUND_SUMMARY, RESTORATION_POLICY, charge_catalog_for_restored

Month = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]

#: A month used before the fund has explicitly configured it gets a generous
#: working cap; admin ``PUT /quota/months/{month}`` tightens the real sheet.
DEFAULT_MONTH_QUOTA = 100_000

#: Request bodies may use the house ``*_code`` naming or the shorter domain
#: vocabulary (``month``/``items``/``catalog_id``/``manifest_id``).
ALIASES = ConfigDict(populate_by_name=True)


# --------------------------------------------------------------------------- #
# Input models
# --------------------------------------------------------------------------- #
class CatalogTitleInput(BaseModel):
    model_config = ALIASES
    code: Ref
    title: str = Field(min_length=1, max_length=120)
    fund_summary_sha: Hash64
    notes: str | None = Field(default=None, max_length=500)


class DonorWorkInput(BaseModel):
    model_config = ALIASES
    code: Ref
    donor: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    work_summary_sha: Hash64 | None = None
    catalog_code: Annotated[Ref | None, Field(validation_alias=AliasChoices(
        "catalog_code", "catalog_id"))] = None


class QuotaTitleInput(BaseModel):
    model_config = ALIASES
    catalog_code: Annotated[Ref, Field(validation_alias=AliasChoices(
        "catalog_code", "catalog_id"))]
    allocated_units: int = Field(default=1, ge=0, le=100_000)


class QuotaMonthInput(BaseModel):
    model_config = ALIASES
    quota_units: Annotated[int, Field(gt=0, le=1_000_000, validation_alias=AliasChoices(
        "quota_units", "quota", "limit"))]
    enforce_quota: bool = True
    titles: Annotated[list[QuotaTitleInput], Field(max_length=500, validation_alias=AliasChoices(
        "titles", "plan", "items"))] = Field(default_factory=list)


class OrderLineInput(BaseModel):
    model_config = ALIASES
    manifest_code: Annotated[Ref, Field(validation_alias=AliasChoices(
        "manifest_code", "manifest_id", "manifest"))]
    catalog_code: Annotated[Ref, Field(validation_alias=AliasChoices(
        "catalog_code", "catalog_id", "catalog"))]
    donor_work_code: Annotated[Ref | None, Field(validation_alias=AliasChoices(
        "donor_work_code", "donor_work_id", "donor_work"))] = None
    restored: bool = False
    line_no: int | None = Field(default=None, ge=1, le=10_000)


class CheckoutOrderInput(BaseModel):
    model_config = ALIASES
    code: Ref
    period_month: Annotated[Month, Field(validation_alias=AliasChoices(
        "period_month", "month", "biz_month"))]
    idempotency_key: Annotated[str, Field(min_length=1, max_length=120, validation_alias=AliasChoices(
        "idempotency_key", "idempotency", "request_key"))]
    source_record_id: Annotated[Ref | None, Field(validation_alias=AliasChoices(
        "source_record_id", "record_id", "reconciliation_id"))] = None
    source: str = Field(default="entry", pattern="^(entry|reconciliation|supplement|retry)$")
    note: str | None = Field(default=None, max_length=500)
    received_at: Annotated[datetime | None, Field(validation_alias=AliasChoices(
        "received_at", "arrived_at", "submitted_at"))] = None
    lines: Annotated[list[OrderLineInput], Field(min_length=1, max_length=500, validation_alias=AliasChoices(
        "lines", "items", "entries"))]


class ReconcileBatchInput(BaseModel):
    model_config = ALIASES
    codes: Annotated[list[Ref], Field(min_length=1, max_length=500, validation_alias=AliasChoices(
        "codes", "order_codes", "orders"))]


class CloseInput(BaseModel):
    model_config = ALIASES
    note: str | None = Field(default=None, max_length=500)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def canonical_request_sha(form: CheckoutOrderInput) -> str:
    payload = json.dumps(
        form.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(payload.encode()).hexdigest()


def charge_key(period_month: str, catalog_code: str, observed_sha: str) -> str:
    return f"{period_month}/{catalog_code}/{observed_sha}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def json_safe(value: Any) -> Any:
    """Recursively turn DB rows/datetimes into JSON-native values (for jsonb snapshots)."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value


def _actor_name(actor: Any) -> str:
    return actor["username"] if isinstance(actor, dict) else str(actor)


#: One join that reconstructs the full per-copy evidence chain bound by a
#: released archive manifest (ring + label optical chain + reverse witness +
#: read-only receipt + exact digest).
EVIDENCE_SQL = """
SELECT m.code AS manifest_code, m.accession_code, m.readback_code, m.manifest_sha,
       m.evidence AS manifest_evidence, m.released_by AS manifest_released_by,
       m.released_at AS manifest_released_at,
       a.title AS accession_title, a.physical_ring, a.license, a.declared_digest,
       r.code AS readback_id, r.expected_sha, r.observed_sha, r.device_receipt, r.recorded_by,
       i.code AS inspection_code, i.label_hex, i.optical_ref, i.collected_by,
       p.orientation, p.score AS optical_score, p.margin AS optical_margin,
       p.nearest_accession,
       w.photo_ref AS reverse_photo_ref, w.physical_ring AS witness_ring, w.witnessed_by
FROM archive_manifests m
JOIN disc_accessions a ON a.code = m.accession_code
JOIN immutable_readbacks r ON r.code = m.readback_code
JOIN label_inspections i ON i.code = r.inspection_code
JOIN label_predictions p ON p.inspection_code = i.code
JOIN reverse_side_witnesses w ON w.inspection_code = i.code
WHERE m.code = ANY(%s)
"""


def verify_evidence(row: dict) -> dict:
    """Re-check the chain rules that the intake pipeline already enforced.

    Raises DomainError(409) when a checkout line would lack its own ring, label
    diagnosis or read-only receipt, or when identities/digests disagree.
    Returns the immutable per-line evidence snapshot.
    """
    required = (
        "manifest_code", "accession_code", "physical_ring", "license", "declared_digest",
        "readback_id", "observed_sha", "device_receipt", "inspection_code", "label_hex",
        "optical_ref", "orientation", "optical_score", "optical_margin",
        "nearest_accession", "reverse_photo_ref", "witness_ring",
    )
    missing = [key for key in required if row.get(key) is None]
    if missing:
        raise DomainError(
            409,
            f"签出实物 {row.get('manifest_code')} 缺少盘环/标签/只读回执证据: {','.join(missing)}",
        )
    if row["license"] == "restricted":
        raise DomainError(409, f"{row['accession_code']} 的许可禁止归档备份与签出")
    if row["observed_sha"] != row["declared_digest"] or row["observed_sha"] != row["expected_sha"]:
        raise DomainError(409, f"{row['manifest_code']} 读回摘要与实物声明摘要不一致")
    if row["physical_ring"] != row["witness_ring"]:
        raise DomainError(409, f"{row['manifest_code']} 盘环号与反面实物核验不一致")
    if row["nearest_accession"] != row["accession_code"] or (
        row["optical_score"] is not None and float(row["optical_score"]) > 0.20
    ) or (row["optical_margin"] is not None and float(row["optical_margin"]) < 0.055):
        raise DomainError(409, f"{row['manifest_code']} 光学标签校勘不支持该实物归属")
    manifest_evidence = row.get("manifest_evidence") or {}
    if manifest_evidence.get("read_only_receipt") != row["device_receipt"]:
        raise DomainError(409, f"{row['manifest_code']} 清单未绑定同一份只读回执")
    if manifest_evidence.get("physical_ring") != row["physical_ring"]:
        raise DomainError(409, f"{row['manifest_code']} 清单绑定的盘环与实物不一致")
    return {
        "manifest_code": row["manifest_code"],
        "manifest_sha": row["manifest_sha"],
        "released_by": row["manifest_released_by"],
        "released_at": row["manifest_released_at"].isoformat() if row.get("manifest_released_at") else None,
        "accession_code": row["accession_code"],
        "accession_title": row["accession_title"],
        "license": row["license"],
        "physical_ring": row["physical_ring"],
        "label": {
            "inspection_code": row["inspection_code"],
            "label_hex": row["label_hex"],
            "optical_ref": row["optical_ref"],
            "orientation": row["orientation"],
            "score": float(row["optical_score"]),
            "margin": float(row["optical_margin"]),
            "nearest_accession": row["nearest_accession"],
            "collected_by": row["collected_by"],
        },
        "reverse_side": {"photo_ref": row["reverse_photo_ref"], "witness_ring": row["witness_ring"]},
        "read_only_receipt": {
            "readback_code": row["readback_id"],
            "device_receipt": row["device_receipt"],
            "observed_sha": row["observed_sha"],
            "recorded_by": row["recorded_by"],
        },
        "verified": True,
        "attribution_policy": RESTORATION_POLICY,
    }


# --------------------------------------------------------------------------- #
# Fund master data
# --------------------------------------------------------------------------- #
def create_catalog_title(conn, form: CatalogTitleInput) -> dict:
    return conn.execute(
        "INSERT INTO film_catalog_titles(code,title,fund_summary_sha,notes) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (form.code, form.title, form.fund_summary_sha, form.notes),
    ).fetchone()


def list_catalog_titles(conn, *, active_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM film_catalog_titles"
    if active_only:
        sql += " WHERE active"
    return conn.execute(sql + " ORDER BY code").fetchall()


def get_catalog_title(conn, code: str) -> dict:
    row = conn.execute("SELECT * FROM film_catalog_titles WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "基金片目不存在")
    return row


def create_donor_work(conn, form: DonorWorkInput) -> dict:
    if form.catalog_code is not None:
        get_catalog_title(conn, form.catalog_code)
    return conn.execute(
        "INSERT INTO donor_works(code,donor,title,work_summary_sha,catalog_code) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (form.code, form.donor, form.title, form.work_summary_sha, form.catalog_code),
    ).fetchone()


def list_donor_works(conn) -> list[dict]:
    return conn.execute(
        "SELECT w.*, c.title AS catalog_title FROM donor_works w "
        "LEFT JOIN film_catalog_titles c ON c.code=w.catalog_code ORDER BY w.code"
    ).fetchall()


# --------------------------------------------------------------------------- #
# Monthly quota sheet
# --------------------------------------------------------------------------- #
def ensure_month(conn, period_month: str) -> dict:
    row = conn.execute(
        "INSERT INTO quota_months(period_month,quota_units,policy) VALUES (%s,%s,%s) "
        "ON CONFLICT (period_month) DO NOTHING RETURNING *",
        (period_month, DEFAULT_MONTH_QUOTA, RESTORATION_POLICY),
    ).fetchone()
    if row is not None:
        return row
    return get_month(conn, period_month)


def get_month(conn, period_month: str, *, lock: bool = False) -> dict:
    query = "SELECT * FROM quota_months WHERE period_month=%s" + (" FOR UPDATE" if lock else "")
    row = conn.execute(query, (period_month,)).fetchone()
    if row is None:
        raise DomainError(404, f"额度月份 {period_month} 未配置")
    return row


def upsert_month(conn, period_month: str, form: QuotaMonthInput) -> dict:
    month = conn.execute(
        "INSERT INTO quota_months(period_month,quota_units,policy,enforce_quota) "
        "VALUES (%s,%s,%s,%s) "
        "ON CONFLICT (period_month) DO UPDATE SET quota_units=EXCLUDED.quota_units, "
        "enforce_quota=EXCLUDED.enforce_quota, policy=EXCLUDED.policy, updated_at=now() "
        "RETURNING *",
        (period_month, form.quota_units, RESTORATION_POLICY, form.enforce_quota),
    ).fetchone()
    conn.execute("DELETE FROM quota_month_titles WHERE period_month=%s", (period_month,))
    if form.titles:
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO quota_month_titles(period_month,catalog_code,allocated_units) "
                "VALUES (%s,%s,%s) ON CONFLICT (period_month,catalog_code) DO UPDATE "
                "SET allocated_units=EXCLUDED.allocated_units",
                [(period_month, item.catalog_code, item.allocated_units) for item in form.titles],
            )
    return month


def list_months(conn) -> list[dict]:
    return conn.execute(
        "SELECT m.*, COALESCE(t.copy_lines,0) AS copy_lines, "
        "COALESCE(t.charged_units,0) AS charged_units, "
        "(SELECT max(version) FROM settlement_closings c WHERE c.period_month=m.period_month) "
        "AS latest_closing_version "
        "FROM quota_months m "
        "LEFT JOIN (SELECT period_month, count(*) AS copy_lines, "
        "count(DISTINCT charge_key) AS charged_units "
        "FROM quota_charge_occurrences GROUP BY period_month) t ON t.period_month=m.period_month "
        "ORDER BY m.period_month DESC"
    ).fetchall()


def list_month_plan(conn, period_month: str) -> list[dict]:
    return conn.execute(
        "SELECT p.period_month, p.catalog_code, p.allocated_units, c.title, c.fund_summary_sha "
        "FROM quota_month_titles p JOIN film_catalog_titles c ON c.code=p.catalog_code "
        "WHERE p.period_month=%s ORDER BY p.catalog_code",
        (period_month,),
    ).fetchall()


# --------------------------------------------------------------------------- #
# Checkout orders (归档签单入口)
# --------------------------------------------------------------------------- #
def get_order_row(conn, code: str, *, lock: bool = False) -> dict:
    query = "SELECT * FROM checkout_orders WHERE code=%s" + (" FOR UPDATE" if lock else "")
    row = conn.execute(query, (code,)).fetchone()
    if row is None:
        raise DomainError(404, "归档签单不存在")
    return row


def order_detail(conn, code: str) -> dict:
    order = get_order_row(conn, code)
    lines = conn.execute(
        "SELECT * FROM checkout_order_lines WHERE order_code=%s ORDER BY line_no", (code,)
    ).fetchall()
    return {"order": order, "lines": lines, "report": order["report"]}


def list_orders(conn, *, period_month: str | None = None, status: str | None = None,
                limit: int = 100) -> list[dict]:
    where, params = [], []
    if period_month:
        where.append("o.period_month=%s")
        params.append(period_month)
    if status:
        where.append("o.status=%s")
        params.append(status)
    sql = (
        "SELECT o.*, (SELECT count(*) FROM checkout_order_lines l WHERE l.order_code=o.code) AS line_count "
        "FROM checkout_orders o"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY o.created_at DESC, o.code DESC LIMIT %s"
    params.append(min(max(limit, 1), 500))
    return conn.execute(sql, params).fetchall()


def create_order(conn, form: CheckoutOrderInput, actor: Any) -> tuple[dict, bool]:
    """Create a checkout order with its evidenced lines.

    Returns ``(detail, created)``; replay of the same idempotency key (or the
    same external source record) returns the original order with ``created=False``
    and never writes a second set of lines.
    """
    request_sha = canonical_request_sha(form)

    replay = conn.execute(
        "SELECT * FROM checkout_orders WHERE idempotency_key=%s", (form.idempotency_key,)
    ).fetchone()
    if replay is not None:
        if replay["request_sha"] != request_sha:
            raise DomainError(409, "同一幂等键被用于不同的签单内容，拒绝重复提交")
        return order_detail(conn, replay["code"]), False

    if form.source_record_id is not None:
        sourced = conn.execute(
            "SELECT code FROM checkout_orders WHERE source_record_id=%s", (form.source_record_id,)
        ).fetchone()
        if sourced is not None:
            return order_detail(conn, sourced["code"]), False

    if conn.execute("SELECT 1 FROM checkout_orders WHERE code=%s", (form.code,)).fetchone():
        raise DomainError(409, f"签单号 {form.code} 已存在")

    ensure_month(conn, form.period_month)

    manifest_codes = [line.manifest_code for line in form.lines]
    evidence = {row["manifest_code"]: row for row in conn.execute(EVIDENCE_SQL, (manifest_codes,)).fetchall()}
    missing = sorted(set(manifest_codes) - set(evidence))
    if missing:
        raise DomainError(
            409, f"以下签出实物缺少完整归档凭据（盘环/标签/只读回执）: {','.join(missing)}"
        )

    catalog_codes = {line.catalog_code for line in form.lines}
    catalogs = {
        row["code"]: row
        for row in conn.execute(
            "SELECT code FROM film_catalog_titles WHERE code = ANY(%s)", (list(catalog_codes),)
        ).fetchall()
    }
    donor_codes = {line.donor_work_code for line in form.lines if line.donor_work_code}
    donors = {
        row["code"]: row
        for row in conn.execute(
            "SELECT * FROM donor_works WHERE code = ANY(%s)", (list(donor_codes),)
        ).fetchall()
    } if donor_codes else {}

    line_rows: list[dict[str, Any]] = []
    seen_line_nos: set[int] = set()
    for index, line in enumerate(form.lines, start=1):
        evidence_row = evidence[line.manifest_code]
        snapshot = verify_evidence(evidence_row)

        if line.catalog_code not in catalogs:
            raise DomainError(404, f"片目归属 {line.catalog_code} 不在基金片目单中，请先登记片目")
        donor = donors.get(line.donor_work_code) if line.donor_work_code else None
        if line.donor_work_code and donor is None:
            raise DomainError(404, f"捐赠方作品 {line.donor_work_code} 未登记")

        _catalog, basis = charge_catalog_for_restored(
            declared_catalog_code=line.catalog_code,
            donor_work_catalog_code=donor["catalog_code"] if donor else None,
        )
        if line.restored and donor is not None and donor["catalog_code"] is not None:
            if donor["catalog_code"] != line.catalog_code:
                raise DomainError(
                    409,
                    f"修复版按基金摘要口径必须归属片目 {donor['catalog_code']}，"
                    f"签单填写的是 {line.catalog_code}，口径不一致",
                )
        if basis != FUND_SUMMARY:  # pragma: no cover - policy is pinned
            raise DomainError(409, "当前结账口径固定为 fund_summary")

        line_no = line.line_no or index
        if line_no in seen_line_nos:
            raise DomainError(422, f"签单清单行号重复: {line_no}")
        seen_line_nos.add(line_no)

        line_rows.append({
            "line_no": line_no,
            "manifest_code": line.manifest_code,
            "accession_code": evidence_row["accession_code"],
            "period_month": form.period_month,
            "catalog_code": line.catalog_code,
            "donor_work_code": line.donor_work_code,
            "restored": line.restored,
            "attribution_basis": RESTORATION_POLICY,
            "observed_sha": evidence_row["observed_sha"],
            "physical_ring": evidence_row["physical_ring"],
            "evidence": Jsonb(snapshot),
        })

    received_at = form.received_at or _now()
    conn.execute(
        "INSERT INTO checkout_orders(code,period_month,idempotency_key,request_sha,"
        "source_record_id,source,note,created_by,received_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (form.code, form.period_month, form.idempotency_key, request_sha,
         form.source_record_id, form.source, form.note, _actor_name(actor), received_at),
    )
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO checkout_order_lines(order_code,line_no,manifest_code,accession_code,"
            "period_month,catalog_code,donor_work_code,restored,attribution_basis,"
            "observed_sha,physical_ring,evidence) "
            "VALUES (%(order_code)s,%(line_no)s,%(manifest_code)s,%(accession_code)s,"
            "%(period_month)s,%(catalog_code)s,%(donor_work_code)s,%(restored)s,"
            "%(attribution_basis)s,%(observed_sha)s,%(physical_ring)s,%(evidence)s)",
            [{"order_code": form.code, **row} for row in line_rows],
        )
    return order_detail(conn, form.code), True


# --------------------------------------------------------------------------- #
# Reconciliation / quota occupation
# --------------------------------------------------------------------------- #
def reconcile(conn, code: str, actor: Any) -> dict:
    """Verify one order and book its deduped quota occupancy.

    Idempotent: a reconciled order returns its stored report and books nothing
    new. Concurrent reconciliations of different orders in the same month are
    serialized on the quota-months row so the cap check is exact.
    """
    order = get_order_row(conn, code, lock=True)
    if order["status"] == "reconciled":
        return {"order": order, "report": order["report"], "replayed": True}

    period_month = order["period_month"]
    month = get_month(conn, period_month, lock=True)

    lines = conn.execute(
        "SELECT * FROM checkout_order_lines WHERE order_code=%s ORDER BY line_no FOR UPDATE", (code,)
    ).fetchall()
    if not lines:
        raise DomainError(409, "签单没有清单行，无法核对")

    evidence = {
        row["manifest_code"]: row
        for row in conn.execute(EVIDENCE_SQL, ([line["manifest_code"] for line in lines],)).fetchall()
    }

    groups: dict[str, list[dict]] = {}
    line_reports: list[dict[str, Any]] = []
    for line in lines:
        evidence_row = evidence.get(line["manifest_code"])
        if evidence_row is None:
            raise DomainError(409, f"签单行 {line['line_no']} 的归档凭据已缺失")
        snapshot = verify_evidence(evidence_row)
        if evidence_row["observed_sha"] != line["observed_sha"]:
            raise DomainError(409, f"签单行 {line['line_no']} 的读回摘要与凭据不一致")
        key = charge_key(period_month, line["catalog_code"], line["observed_sha"])
        groups.setdefault(key, []).append(line)
        line_reports.append({
            "line_id": line["id"],
            "line_no": line["line_no"],
            "manifest_code": line["manifest_code"],
            "accession_code": line["accession_code"],
            "physical_ring": line["physical_ring"],
            "label": snapshot["label"],
            "read_only_receipt": snapshot["read_only_receipt"],
            "observed_sha": line["observed_sha"],
            "catalog_code": line["catalog_code"],
            "donor_work_code": line["donor_work_code"],
            "restored": line["restored"],
            "attribution_basis": line["attribution_basis"],
            "charge_key": key,
        })

    existing_keys = {
        row["charge_key"]
        for row in conn.execute(
            "SELECT charge_key FROM quota_charges WHERE period_month=%s", (period_month,)
        ).fetchall()
    }
    new_keys = [key for key in groups if key not in existing_keys]

    if month["status"] == "open" and month["enforce_quota"]:
        prospective = len(existing_keys) + len(new_keys)
        if prospective > month["quota_units"]:
            raise DomainError(
                409,
                f"月度片目额度不足：{period_month} 已占 {len(existing_keys)} 个片目额度，"
                f"本签单新增 {len(new_keys)} 个，额度上限 {month['quota_units']}；"
                f"相同读回摘要的重复份不新增占用",
            )

    for line in lines:
        key = charge_key(period_month, line["catalog_code"], line["observed_sha"])
        conn.execute(
            "INSERT INTO quota_charge_occurrences(period_month,order_code,line_id,manifest_code,"
            "accession_code,physical_ring,observed_sha,catalog_code,donor_work_code,restored,"
            "attribution_basis,charge_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (period_month, code, line["id"], line["manifest_code"], line["accession_code"],
             line["physical_ring"], line["observed_sha"], line["catalog_code"],
             line["donor_work_code"], line["restored"], line["attribution_basis"], key),
        )

    charges_report: list[dict[str, Any]] = []
    for key, group_lines in groups.items():
        first = group_lines[0]
        conn.execute(
            "INSERT INTO quota_charges(period_month,catalog_code,observed_sha,charge_key,"
            "copy_count,first_order_code,first_line_id) VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (period_month,catalog_code,observed_sha) DO UPDATE SET "
            "copy_count=quota_charges.copy_count+EXCLUDED.copy_count, last_seen_at=now()",
            (period_month, first["catalog_code"], first["observed_sha"], key,
             len(group_lines), code, first["id"]),
        )
        charges_report.append({
            "charge_key": key,
            "catalog_code": first["catalog_code"],
            "observed_sha": first["observed_sha"],
            "copies_in_order": len(group_lines),
            "line_ids": [line["id"] for line in group_lines],
            "manifest_codes": [line["manifest_code"] for line in group_lines],
        })

    copy_counts = {
        row["charge_key"]: row["copy_count"]
        for row in conn.execute(
            "SELECT charge_key, copy_count FROM quota_charges WHERE period_month=%s", (period_month,)
        ).fetchall()
    }
    for charge in charges_report:
        charge["total_copy_count"] = copy_counts[charge["charge_key"]]

    report = {
        "order_code": code,
        "period_month": period_month,
        "policy": RESTORATION_POLICY,
        "reconciled_at": _now().isoformat(),
        "line_count": len(lines),
        "distinct_charges": len(groups),
        "new_charges": len(new_keys),
        "collapsed_copies_in_order": len(lines) - len(groups),
        "lines": line_reports,
        "charges": charges_report,
    }
    conn.execute(
        "UPDATE checkout_orders SET status='reconciled', reconciled_by=%s, "
        "reconciled_at=now(), report=%s WHERE code=%s",
        (_actor_name(actor), Jsonb(report), code),
    )
    refreshed = get_order_row(conn, code)
    return {"order": refreshed, "report": report, "replayed": False}


# --------------------------------------------------------------------------- #
# Month reports and immutable closings
# --------------------------------------------------------------------------- #
def month_report(conn, period_month: str) -> dict:
    month = get_month(conn, period_month)
    order_totals = conn.execute(
        "SELECT count(*) AS order_count, "
        "count(*) FILTER (WHERE status='reconciled') AS reconciled_order_count, "
        "count(*) FILTER (WHERE to_char(received_at AT TIME ZONE 'UTC','YYYY-MM') > %s) AS late_order_count "
        "FROM checkout_orders WHERE period_month=%s",
        (period_month, period_month),
    ).fetchone()
    charge_totals = conn.execute(
        "SELECT count(*) AS copy_lines, count(DISTINCT charge_key) AS charged_units "
        "FROM quota_charge_occurrences WHERE period_month=%s",
        (period_month,),
    ).fetchone()
    by_catalog = conn.execute(
        "SELECT c.code AS catalog_code, c.title AS catalog_title, c.fund_summary_sha, c.active, "
        "COALESCE(p.allocated_units,0) AS allocated_units, "
        "CASE WHEN p.catalog_code IS NOT NULL THEN true ELSE false END AS on_plan, "
        "count(o.id) AS copy_lines, count(DISTINCT o.charge_key) AS charged_units, "
        "count(DISTINCT o.order_code) AS orders, bool_or(o.restored) AS has_restored "
        "FROM film_catalog_titles c "
        "LEFT JOIN quota_month_titles p ON p.period_month=%s AND p.catalog_code=c.code "
        "LEFT JOIN quota_charge_occurrences o ON o.period_month=%s AND o.catalog_code=c.code "
        "GROUP BY c.code, c.title, c.fund_summary_sha, c.active, p.allocated_units, p.catalog_code "
        "HAVING count(o.id) > 0 OR p.catalog_code IS NOT NULL OR c.active "
        "ORDER BY c.code",
        (period_month, period_month),
    ).fetchall()
    charges = conn.execute(
        "SELECT q.charge_key, q.catalog_code, q.observed_sha, q.copy_count, "
        "q.first_order_code, q.first_seen_at, q.last_seen_at, c.title AS catalog_title, "
        "(SELECT jsonb_agg(jsonb_build_object('order_code', o.order_code, 'line_id', o.line_id, "
        " 'manifest_code', o.manifest_code, 'physical_ring', o.physical_ring, "
        " 'donor_work_code', o.donor_work_code, 'restored', o.restored) ORDER BY o.id) "
        " FROM quota_charge_occurrences o WHERE o.charge_key=q.charge_key) AS copies "
        "FROM quota_charges q JOIN film_catalog_titles c ON c.code=q.catalog_code "
        "WHERE q.period_month=%s ORDER BY q.catalog_code, q.first_seen_at, q.charge_key",
        (period_month,),
    ).fetchall()
    latest = conn.execute(
        "SELECT version, closed_by, closed_at, basis_sha FROM settlement_closings "
        "WHERE period_month=%s ORDER BY version DESC LIMIT 1",
        (period_month,),
    ).fetchone()

    charged_units = charge_totals["charged_units"]
    copy_lines = charge_totals["copy_lines"]
    return json_safe({
        "period_month": period_month,
        "status": month["status"],
        "policy": month["policy"],
        "quota_units": month["quota_units"],
        "enforce_quota": month["enforce_quota"],
        "order_count": order_totals["order_count"],
        "reconciled_order_count": order_totals["reconciled_order_count"],
        "late_order_count": order_totals["late_order_count"],
        "copy_lines": copy_lines,
        "charged_units": charged_units,
        "dedup_saved_units": copy_lines - charged_units,
        "remaining_units": month["quota_units"] - charged_units,
        "over_quota": charged_units > month["quota_units"],
        "by_catalog": by_catalog,
        "charges": charges,
        "plan": list_month_plan(conn, period_month),
        "latest_closing": latest,
    })


def list_closings(conn, period_month: str) -> list[dict]:
    get_month(conn, period_month)
    return conn.execute(
        "SELECT id, period_month, version, policy, quota_units, charged_units, copy_lines, "
        "dedup_saved_units, late_order_count, basis_sha, note, closed_by, closed_at "
        "FROM settlement_closings WHERE period_month=%s ORDER BY version",
        (period_month,),
    ).fetchall()


def get_closing(conn, period_month: str, version: int) -> dict:
    row = conn.execute(
        "SELECT * FROM settlement_closings WHERE period_month=%s AND version=%s",
        (period_month, version),
    ).fetchone()
    if row is None:
        raise DomainError(404, f"{period_month} 第 {version} 版结账证书不存在")
    return row


def close_month(conn, period_month: str, actor: Any, note: str | None = None) -> dict:
    """Append the next immutable closing certificate for the month.

    The first closing freezes the month's then-reported 片目 basis. Late
    reconciliations booked afterwards belong to the same ``period_month``;
    closing again appends version N+1 instead of overwriting history.
    """
    get_month(conn, period_month, lock=True)
    report = month_report(conn, period_month)
    version = conn.execute(
        "SELECT COALESCE(max(version), 0) + 1 AS next_version "
        "FROM settlement_closings WHERE period_month=%s",
        (period_month,),
    ).fetchone()["next_version"]

    basis_payload = {
        "period_month": period_month,
        "version": version,
        "policy": report["policy"],
        "quota_units": report["quota_units"],
        "charged_units": report["charged_units"],
        "copy_lines": report["copy_lines"],
        "dedup_saved_units": report["dedup_saved_units"],
        "late_order_count": report["late_order_count"],
        "by_catalog": [
            {"catalog_code": row["catalog_code"], "charged_units": row["charged_units"],
             "copy_lines": row["copy_lines"]}
            for row in report["by_catalog"]
        ],
        "charges": [
            {"charge_key": row["charge_key"], "catalog_code": row["catalog_code"],
             "observed_sha": row["observed_sha"], "copy_count": row["copy_count"]}
            for row in report["charges"]
        ],
    }
    basis_sha = sha256(
        json.dumps(basis_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                   default=str).encode()
    ).hexdigest()

    closing = conn.execute(
        "INSERT INTO settlement_closings(period_month,version,policy,quota_units,charged_units,"
        "copy_lines,dedup_saved_units,late_order_count,report,basis_sha,note,closed_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (period_month, version, report["policy"], report["quota_units"],
         report["charged_units"], report["copy_lines"], report["dedup_saved_units"],
         report["late_order_count"], Jsonb(report), basis_sha, note, _actor_name(actor)),
    ).fetchone()
    conn.execute(
        "UPDATE quota_months SET status='closed', closed_at=COALESCE(closed_at, now()), "
        "updated_at=now() WHERE period_month=%s",
        (period_month,),
    )
    return closing
