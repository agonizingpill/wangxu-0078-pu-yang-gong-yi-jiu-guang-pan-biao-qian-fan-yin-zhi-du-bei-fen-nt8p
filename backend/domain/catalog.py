"""Record physical archive media and the independent approved content digest."""
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel,Field,StringConstraints
from psycopg.types.json import Jsonb
from core.errors import DomainError

Ref=Annotated[str,StringConstraints(strip_whitespace=True,pattern=r"^[A-Z0-9-]{3,35}$")]
Hash16=Annotated[str,StringConstraints(pattern=r"^[0-9a-f]{16}$")]
Hash64=Annotated[str,StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Radius=Annotated[float,Field(ge=0,le=1)]


class License(StrEnum):
    AUTHORISED="authorised"
    PUBLIC_DOMAIN="public_domain"
    RESTRICTED="restricted"


class AccessionInput(BaseModel):
    code:Ref
    title:str=Field(min_length=3,max_length=120)
    physical_ring:Ref
    license:License
    declared_digest:Hash64
    prototype_hex:Hash16
    radial_landmarks:list[Radius]=Field(min_length=6,max_length=6)


def accession(conn,code,*,lock=False):
    query="SELECT * FROM disc_accessions WHERE code=%s"
    row=conn.execute(query+(" FOR UPDATE" if lock else ""),(code,)).fetchone()
    if row is None:
        raise DomainError(404,"Archive disc accession not found")
    return row


def add(conn,form):
    return conn.execute("INSERT INTO disc_accessions VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code,form.title,form.physical_ring,form.license.value,form.declared_digest,
                         form.prototype_hex,Jsonb(form.radial_landmarks))).fetchone()


def eligible(item):
    if item["license"]==License.RESTRICTED:
        raise DomainError(409,"This accession license prohibits archive backing")
