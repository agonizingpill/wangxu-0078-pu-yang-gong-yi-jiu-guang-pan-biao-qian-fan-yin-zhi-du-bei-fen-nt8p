"""Fixed attribution convention for restored versions, applied through month closing.

口径决定（本任务一次性定死，所有签单录入、核对、月报与结账证书都走这里）：

    修复版按【基金摘要】算，不按捐赠方作品另立片目。

理由：基金按月核的是基金片目单（``film_catalog_titles``，以基金认定的
``fund_summary_sha`` 为摘要基准）。修复版与母片是同一基金片目的不同读回内容；
捐赠方作品（``donor_works``）只记录捐赠来源、捐赠方标题与作品摘要，作为每行的
来源凭据快照保留，不产生独立的片目额度。若改按捐赠方作品算，同一部片会随每个
捐赠方/修复版本碎裂成多个片目，正是月底用量超出片目单、额度提前用光的根因。

The constant is intentionally not exposed as a per-request choice: mixed
precedents must not re-enter the settlement after this convention is set.
"""

FUND_SUMMARY = "fund_summary"
DONOR_WORK = "donor_work"

#: 全系统唯一沿用的修复版归属口径。
RESTORATION_POLICY = FUND_SUMMARY

POLICIES = (FUND_SUMMARY, DONOR_WORK)


def charge_catalog_for_restored(*, declared_catalog_code: str,
                                donor_work_catalog_code: str | None) -> tuple[str, str]:
    """Resolve the quota catalog for one restored checkout line.

    Returns ``(catalog_code_to_charge, attribution_basis)``. Under the fixed
    fund-summary convention a restored line is charged to the fund catalog
    linked from the donor work when that link exists; the declared line
    attribution must agree with it (the entry service enforces that).
    """
    if RESTORATION_POLICY != FUND_SUMMARY:  # pragma: no cover - policy is pinned
        if donor_work_catalog_code:
            return donor_work_catalog_code, DONOR_WORK
        return declared_catalog_code, DONOR_WORK
    return declared_catalog_code, FUND_SUMMARY
