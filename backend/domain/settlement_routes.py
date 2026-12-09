"""HTTP entry points for the fund monthly quota settlement (归档签单结清)."""
import time
from math import ceil

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.access import allow
from core.db import transaction
from domain import settlement

router = APIRouter(tags=["Fund quota settlement"])


# --------------------------------------------------------------------------- #
# Fund catalog master data
# --------------------------------------------------------------------------- #
@router.post("/catalog-titles", status_code=201)
@router.post("/catalogs", status_code=201)
def create_catalog(form: settlement.CatalogTitleInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return settlement.create_catalog_title(conn, form)


@router.get("/catalog-titles")
@router.get("/catalogs")
def list_catalogs(active_only: bool = False, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_catalog_titles(conn, active_only=active_only)


@router.post("/donor-works", status_code=201)
def create_donor_work(form: settlement.DonorWorkInput, actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return settlement.create_donor_work(conn, form)


@router.get("/donor-works")
def list_donor_works(_actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_donor_works(conn)


# --------------------------------------------------------------------------- #
# Monthly quota sheet and reports
# --------------------------------------------------------------------------- #
@router.put("/quota/months/{period_month}")
@router.put("/quota/{period_month}")
def configure_month(period_month: str, form: settlement.QuotaMonthInput,
                    _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return settlement.upsert_month(conn, period_month, form)


@router.get("/quota/months")
def list_quota_months(_actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_months(conn)


@router.get("/quota/months/{period_month}")
@router.get("/quota/{period_month}")
def quota_month_report(period_month: str, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.month_report(conn, period_month)


@router.get("/quota/months/{period_month}/plan")
def quota_month_plan(period_month: str, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_month_plan(conn, period_month)


@router.post("/quota/months/{period_month}/close", status_code=201)
@router.post("/quota/{period_month}/close", status_code=201)
def close_month(period_month: str, form: settlement.CloseInput | None = None,
                actor=Depends(allow("admin"))):
    with transaction() as conn:
        return settlement.close_month(conn, period_month, actor, note=form.note if form else None)


@router.get("/quota/months/{period_month}/closings")
@router.get("/quota/{period_month}/closings")
def list_closings(period_month: str, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_closings(conn, period_month)


@router.get("/quota/months/{period_month}/closings/{version}")
@router.get("/quota/{period_month}/closings/{version}")
def get_closing(period_month: str, version: int, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.get_closing(conn, period_month, version)


# --------------------------------------------------------------------------- #
# Archive checkout orders (归档签单入口)
# --------------------------------------------------------------------------- #
@router.post("/checkout-orders", status_code=201)
@router.post("/sign-orders", status_code=201)
def create_checkout_order(form: settlement.CheckoutOrderInput, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        detail, created = settlement.create_order(conn, form, actor)
    # Idempotent replay keeps the original status code semantics at 200.
    return JSONResponse(status_code=201 if created else 200, content=jsonable_encoder(detail))


@router.get("/checkout-orders")
@router.get("/sign-orders")
def list_checkout_orders(period_month: str | None = None,
                        status: str | None = Query(default=None, pattern="^(registered|reconciled)$"),
                        limit: int = Query(default=100, ge=1, le=500),
                        _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.list_orders(conn, period_month=period_month, status=status, limit=limit)


@router.get("/checkout-orders/{code}")
@router.get("/sign-orders/{code}")
def get_checkout_order(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return settlement.order_detail(conn, code)


@router.post("/checkout-orders/{code}/reconcile")
@router.post("/sign-orders/{code}/reconcile")
def reconcile_checkout_order(code: str, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return settlement.reconcile(conn, code, actor)


@router.post("/checkout-orders/reconcile-batch")
@router.post("/sign-orders/reconcile-batch")
def reconcile_batch(form: settlement.ReconcileBatchInput, actor=Depends(allow("operator", "admin"))):
    """Reconcile many 签单 in independent transactions; report per-order latency."""
    results = []
    started = time.perf_counter()
    for code in form.codes:
        item_started = time.perf_counter()
        try:
            with transaction() as conn:
                outcome = settlement.reconcile(conn, code, actor)
            results.append({
                "code": code,
                "ok": True,
                "replayed": bool(outcome.get("replayed")),
                "distinct_charges": outcome["report"]["distinct_charges"],
                "new_charges": outcome["report"]["new_charges"],
                "elapsed_ms": round((time.perf_counter() - item_started) * 1000, 2),
            })
        except Exception as exc:  # per-order isolation: one bad order fails alone
            status = getattr(exc, "status", 500)
            detail = getattr(exc, "detail", str(exc))
            results.append({
                "code": code,
                "ok": False,
                "status": status,
                "error": detail,
                "elapsed_ms": round((time.perf_counter() - item_started) * 1000, 2),
            })
    ok_durations = sorted(item["elapsed_ms"] for item in results if item["ok"])
    p90_ms = ok_durations[min(len(ok_durations) - 1, ceil(0.9 * len(ok_durations)) - 1)] if ok_durations else None
    return {
        "total": len(results),
        "succeeded": sum(1 for item in results if item["ok"]),
        "failed": sum(1 for item in results if not item["ok"]),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "p90_reconcile_ms": p90_ms,
        "max_reconcile_ms": max((item["elapsed_ms"] for item in results), default=None),
        "within_2_5s": sum(1 for ms in ok_durations if ms <= 2500),
        "results": results,
    }
