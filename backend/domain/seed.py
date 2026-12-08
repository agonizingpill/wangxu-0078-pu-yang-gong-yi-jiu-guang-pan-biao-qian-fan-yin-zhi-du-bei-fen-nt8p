"""Seed three synthetic archive discs with distinct label shapes and rights."""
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
