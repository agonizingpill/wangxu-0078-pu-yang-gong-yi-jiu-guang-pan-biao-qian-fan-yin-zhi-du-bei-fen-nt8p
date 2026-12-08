CREATE TABLE immutable_readbacks(code text PRIMARY KEY, inspection_code text UNIQUE NOT NULL REFERENCES label_inspections(code),
    expected_sha text NOT NULL, observed_sha text NOT NULL, device_receipt text UNIQUE NOT NULL,
    recorded_by text NOT NULL REFERENCES users(username), CHECK(expected_sha=observed_sha));
CREATE TABLE archive_manifests(code text PRIMARY KEY, accession_code text UNIQUE NOT NULL REFERENCES disc_accessions(code),
    readback_code text UNIQUE NOT NULL REFERENCES immutable_readbacks(code), manifest_sha text NOT NULL CHECK(length(manifest_sha)=64),
    evidence jsonb NOT NULL, released_by text NOT NULL REFERENCES users(username), released_at timestamptz NOT NULL DEFAULT now());
