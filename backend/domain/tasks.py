"""Calculate label nearest neighbours in the durable worker."""
from core.errors import DomainError
from domain.inspections import calculate


def run(conn,kind,payload):
    if kind=="orient_disc_label":
        return calculate(conn,payload["code"])
    raise DomainError(422,"Unknown archive label worker task")
