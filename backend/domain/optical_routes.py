"""Expose media accessions, label analysis and physical reverse verification."""
from fastapi import APIRouter,Depends
from core.access import allow
from core.db import transaction
from domain import catalog,inspections

router=APIRouter(tags=["Synthetic optical labels"])


@router.post("/accessions",status_code=201)
def add(form:catalog.AccessionInput,_actor=Depends(allow("admin"))):
    with transaction() as conn:
        return catalog.add(conn,form)


@router.get("/accessions/{code}")
def register(code:str,_actor=Depends(allow())):
    with transaction() as conn:
        return catalog.accession(conn,code)


@router.post("/accessions/{code}/labels",status_code=201)
def take(code:str,form:inspections.ImageInput,actor=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return inspections.create(conn,code,form,actor["username"])


@router.post("/labels/{code}/predict",status_code=202)
def infer(code:str,_actor=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return {"job":inspections.queue(conn,code)}


@router.get("/labels/{code}/predict")
def learn(code:str,_actor=Depends(allow())):
    with transaction() as conn:
        return inspections.prediction(conn,code)


@router.post("/labels/{code}/reverse-proof",status_code=201)
def confirm(code:str,form:inspections.ReverseInput,actor=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return inspections.reverse(conn,code,form,actor["username"])
