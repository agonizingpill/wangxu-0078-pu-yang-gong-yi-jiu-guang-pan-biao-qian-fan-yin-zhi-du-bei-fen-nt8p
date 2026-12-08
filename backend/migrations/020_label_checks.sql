CREATE TABLE label_inspections(code text PRIMARY KEY, accession_code text NOT NULL REFERENCES disc_accessions(code),
    label_hex text NOT NULL, radii jsonb NOT NULL CHECK(jsonb_array_length(radii)=6), optical_ref text NOT NULL UNIQUE,
    collected_by text NOT NULL REFERENCES users(username));
CREATE TABLE label_predictions(inspection_code text PRIMARY KEY REFERENCES label_inspections(code),
    nearest_accession text NOT NULL REFERENCES disc_accessions(code), orientation text NOT NULL CHECK(orientation IN ('face','mirrored')),
    score float NOT NULL, margin float NOT NULL, candidates jsonb NOT NULL, reference_digest text NOT NULL CHECK(length(reference_digest)=64));
CREATE TABLE reverse_side_witnesses(inspection_code text PRIMARY KEY REFERENCES label_inspections(code),
    physical_ring text NOT NULL, photo_ref text NOT NULL UNIQUE, witnessed_by text NOT NULL REFERENCES users(username));
