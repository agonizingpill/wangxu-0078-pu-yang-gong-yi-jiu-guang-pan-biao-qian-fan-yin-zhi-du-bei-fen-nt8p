"""Expose offline read-back intake and archive release verification."""
from fastapi import APIRouter,Depends
from core.access import allow
from core.db import transaction
from domain import manifests,readbacks

router=APIRouter(tags=["Immutable archive receipts"])


@router.post("/labels/{code}/readbacks",status_code=201)
def capture(code:str,form:readbacks.ReadbackInput,actor=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return readbacks.record(conn,code,form,actor["username"])


@router.get("/readbacks/{code}")
def inspect(code:str,_actor=Depends(allow())):
    with transaction() as conn:
        return readbacks.readback(conn,code)


@router.post("/accessions/{code}/manifests",status_code=201)
def sign(code:str,form:manifests.ReleaseInput,actor=Depends(allow("admin"))):
    with transaction() as conn:
        return manifests.release(conn,code,form,actor["username"])


@router.get("/manifests/{code}")
def verify(code:str,_actor=Depends(allow())):
    with transaction() as conn:
        return manifests.get(conn,code)
