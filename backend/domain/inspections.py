"""Record optical label evidence and its reproducible nearest prototype."""
from pydantic import BaseModel,Field
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.catalog import Hash16,Radius,Ref,accession
from domain.label_metric import closest


class ImageInput(BaseModel):
    code:Ref
    label_hex:Hash16
    radii:list[Radius]=Field(min_length=6,max_length=6)
    optical_ref:Ref


class ReverseInput(BaseModel):
    physical_ring:Ref
    photo_ref:Ref
    reverse_checked:bool


def inspection(conn,code,*,lock=False):
    query="SELECT * FROM label_inspections WHERE code=%s"
    row=conn.execute(query+(" FOR UPDATE" if lock else ""),(code,)).fetchone()
    if row is None:
        raise DomainError(404,"Label inspection not found")
    return row


def create(conn,code,form,actor):
    accession(conn,code)
    return conn.execute("INSERT INTO label_inspections VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code,code,form.label_hex,Jsonb(form.radii),form.optical_ref,actor)).fetchone()


def reverse(conn,code,form,actor):
    image=inspection(conn,code,lock=True)
    expected=accession(conn,image["accession_code"])
    if not form.reverse_checked or expected["physical_ring"]!=form.physical_ring:
        raise DomainError(409,"Matching physical ring on the reverse side must be witnessed")
    return conn.execute("INSERT INTO reverse_side_witnesses VALUES (%s,%s,%s,%s) RETURNING *",
                        (code,form.physical_ring,form.photo_ref,actor)).fetchone()


def queue(conn,code):
    inspection(conn,code)
    return enqueue(conn,"orient_disc_label",{"code":code})


def prediction(conn,code,*,required=True):
    row=conn.execute("SELECT * FROM label_predictions WHERE inspection_code=%s",(code,)).fetchone()
    if required and not row:
        raise DomainError(409,"Optical label diagnosis is missing")
    return row


def calculate(conn,code):
    image=inspection(conn,code,lock=True)
    prior=prediction(conn,code,required=False)
    if prior:
        return prior
    candidates,digest=closest(conn,image)
    selected=candidates[0]
    return conn.execute("INSERT INTO label_predictions VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                        (code,selected["code"],selected["orientation"],selected["distance"],
                         candidates[1]["distance"]-selected["distance"],Jsonb(candidates),digest)).fetchone()
