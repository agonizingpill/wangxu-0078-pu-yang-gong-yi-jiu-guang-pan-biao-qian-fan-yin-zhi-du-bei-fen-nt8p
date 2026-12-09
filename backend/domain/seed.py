"""Seed synthetic archive discs plus the fund quota settlement master data."""
from hashlib import sha256

from psycopg.types.json import Jsonb


def seed(conn):
    entries=[
        ("DISC-TIDE","潮桥公益活动剪辑","RING-TIDE","authorised","84f0330fa55a1c72",[.12,.42,.75,.88,.56,.17]),
        ("DISC-DOCK","埠头公开讲解录影","RING-DOCK","public_domain","33cc5a8100ff6e99",[.68,.25,.38,.20,.61,.74]),
        ("DISC-CLOSED","暂存未授权校样","RING-CLOSED","restricted","f10ca3b465f2de07",[.53,.81,.31,.63,.45,.22]),
    ]
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO disc_accessions VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                           [(code,text,ring,rights,sha256(("synthetic:"+code).encode()).hexdigest(),sig,Jsonb(marks))
                            for code,text,ring,rights,sig,marks in entries])
    seed_quota_master(conn)


def _sha(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def seed_quota_master(conn):
    """Fund 片目单 / 捐赠方作品 / 当月额度配置（幂等，只放主数据，不造用量）。"""
    catalogs = [
        # code, title, fund summary (与 DISC-TIDE 的声明摘要一致，便于演示同片签出)
        ("CAT-TIDE-01", "潮桥公益活动剪辑（基金片目）", _sha("synthetic:DISC-TIDE"),
         "基金摘要口径的潮桥社区活动母片"),
        ("CAT-DOCK-01", "埠头公开讲解录影（基金片目）", _sha("synthetic:DISC-DOCK"),
         "公共领域埠头讲解片"),
        ("CAT-RESTORE-01", "潮桥旧影（修复版母片，基金摘要）", _sha("fund:CAT-RESTORE-01"),
         "修复版统一归并到该基金片目，不按捐赠方作品另立额度"),
    ]
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO film_catalog_titles(code,title,fund_summary_sha,notes) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT (code) DO NOTHING",
            catalogs,
        )
    conn.execute(
        "INSERT INTO donor_works(code,donor,title,work_summary_sha,catalog_code) VALUES "
        "('DW-RESTORE-TIDE','潮桥影像合作社','《潮桥旧影》4K 修复版',%s,'CAT-RESTORE-01') "
        "ON CONFLICT (code) DO NOTHING",
        (_sha("donor:DW-RESTORE-TIDE"),),
    )
    # 当班月份（演示日 2026-12）的基金额度片目单；额度给足，核对压测不会被种子配置拦截。
    conn.execute(
        "INSERT INTO quota_months(period_month,quota_units,policy,enforce_quota,status) "
        "VALUES ('2026-12',1000000,'fund_summary',true,'open') "
        "ON CONFLICT (period_month) DO NOTHING",
    )
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO quota_month_titles(period_month,catalog_code,allocated_units) "
            "VALUES ('2026-12',%s,%s) ON CONFLICT (period_month,catalog_code) DO NOTHING",
            [("CAT-TIDE-01", 20), ("CAT-DOCK-01", 20), ("CAT-RESTORE-01", 10)],
        )
