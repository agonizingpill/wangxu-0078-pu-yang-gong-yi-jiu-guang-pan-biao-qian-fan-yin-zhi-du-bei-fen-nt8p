"""Release one independent archive receipt bound to the exact read-back digest."""
from hashlib import sha256
import json

from pydantic import BaseModel
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.catalog import Ref,accession,eligible
from domain.inspections import inspection,prediction
from domain.readbacks import readback


class ReleaseInput(BaseModel):
    code:Ref
    readback_code:Ref


def get(conn,code):
    row=conn.execute("SELECT * FROM archive_manifests WHERE code=%s",(code,)).fetchone()
    if not row:
        raise DomainError(404,"No released archive manifest")
    return row


def release(conn,code,form,actor):
    physical=accession(conn,code,lock=True)
    eligible(physical)
    proof=readback(conn,form.readback_code)
    considered=inspection(conn,proof["inspection_code"])
    if considered["accession_code"]!=code or proof["observed_sha"]!=physical["declared_digest"]:
        raise DomainError(409,"Read-back is not from this accession and exact content")
    witness=conn.execute("SELECT * FROM reverse_side_witnesses WHERE inspection_code=%s",
                         (proof["inspection_code"],)).fetchone()
    if actor in {proof["recorded_by"],witness["witnessed_by"],considered["collected_by"]}:
        raise DomainError(409,"Manifest reviewer must be independent of physical evidence")
    data={"accession":code,"physical_ring":physical["physical_ring"],"side_photo":witness["photo_ref"],
          "observed_sha":proof["observed_sha"],"read_only_receipt":proof["device_receipt"],
          "orientation":prediction(conn,proof["inspection_code"])["orientation"]}
    digest=sha256(json.dumps(data,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return conn.execute("INSERT INTO archive_manifests(code,accession_code,readback_code,manifest_sha,evidence,released_by) "
                        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code,code,form.readback_code,digest,Jsonb(data),actor)).fetchone()
