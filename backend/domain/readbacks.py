"""Reconcile authorised accession identity, reverse witness and immutable content."""
from pydantic import BaseModel

from core.errors import DomainError
from domain.catalog import Hash64,Ref,accession,eligible
from domain.inspections import inspection,prediction


class ReadbackInput(BaseModel):
    code:Ref
    observed_sha:Hash64
    device_receipt:Ref
    write_blocked:bool


def readback(conn,code):
    row=conn.execute("SELECT * FROM immutable_readbacks WHERE code=%s",(code,)).fetchone()
    if row is None:
        raise DomainError(404,"Read-only archive evidence not found")
    return row


def record(conn,code,form,actor):
    scan=inspection(conn,code,lock=True)
    expected=accession(conn,scan["accession_code"])
    eligible(expected)
    found=prediction(conn,code)
    if found["nearest_accession"]!=expected["code"] or found["score"]>.20 or found["margin"]<.055:
        raise DomainError(409,"Optical label identity does not support this accession")
    check=conn.execute("SELECT * FROM reverse_side_witnesses WHERE inspection_code=%s",(code,)).fetchone()
    if check is None:
        raise DomainError(409,"Physical reverse-side evidence is required")
    if not form.write_blocked or form.observed_sha!=expected["declared_digest"]:
        raise DomainError(409,"Read-only capture needs the exact declared content digest")
    return conn.execute("INSERT INTO immutable_readbacks VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code,code,expected["declared_digest"],form.observed_sha,form.device_receipt,actor)).fetchone()
