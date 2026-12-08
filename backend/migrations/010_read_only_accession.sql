CREATE TABLE disc_accessions(code text PRIMARY KEY, title text NOT NULL, physical_ring text NOT NULL UNIQUE,
    license text NOT NULL CHECK(license IN ('authorised','public_domain','restricted')),
    declared_digest text NOT NULL CHECK(declared_digest ~ '^[0-9a-f]{64}$'),
    prototype_hex text NOT NULL CHECK(prototype_hex ~ '^[0-9a-f]{16}$'),
    radial_landmarks jsonb NOT NULL CHECK(jsonb_array_length(radial_landmarks)=6));
