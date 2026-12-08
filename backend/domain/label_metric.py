"""Rank direct and mirrored label prototypes against measured radial marks."""
from hashlib import sha256
import json


def mirror_hash(text):
    bits=f"{int(text,16):064b}"
    mirror="".join(bits[index:index+8][::-1] for index in range(0,64,8))
    return f"{int(mirror,2):016x}"


def metric(sample,prototype,radii):
    hashing=(int(sample["label_hex"],16)^int(prototype,16)).bit_count()/64
    landmark=sum(abs(a-b) for a,b in zip(sample["radii"],radii,strict=True))/6
    return .65*hashing+.35*landmark


def closest(conn,observed):
    inventory=conn.execute("SELECT code,prototype_hex,radial_landmarks FROM disc_accessions ORDER BY code").fetchall()
    ranked=[]
    for item in inventory:
        for orientation in ("face","mirrored"):
            ref=item["prototype_hex"]
            radial=item["radial_landmarks"]
            if orientation=="mirrored":
                ref=mirror_hash(ref)
                radial=radial[::-1]
            ranked.append({"code":item["code"],"orientation":orientation,"distance":metric(observed,ref,radial)})
    ranked.sort(key=lambda row:(row["distance"],row["code"],row["orientation"]))
    digest=sha256(json.dumps(inventory,sort_keys=True).encode()).hexdigest()
    return ranked[:4], digest
