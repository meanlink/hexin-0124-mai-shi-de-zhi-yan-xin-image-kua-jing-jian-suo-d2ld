CREATE TABLE core_stock_claims (
    pair_key TEXT PRIMARY KEY CHECK (length(pair_key) BETWEEN 3 AND 140),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    "bore" TEXT REFERENCES boreholes(record_id) NOT NULL,
    "first_segment" TEXT REFERENCES core_slabs(record_id) NOT NULL,
    "second_segment" TEXT REFERENCES core_slabs(record_id) NOT NULL,
    "first_quota" INTEGER CHECK ("first_quota" BETWEEN 1 AND 1000000) NOT NULL,
    "second_quota" INTEGER CHECK ("second_quota" BETWEEN 1 AND 1000000) NOT NULL,
    "shift" TEXT CHECK (length(trim("shift")) BETWEEN 2 AND 24) NOT NULL,
    claimed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX core_stock_claims_by_bore
    ON core_stock_claims ("bore");
CREATE INDEX core_stock_claims_by_first
    ON core_stock_claims ("first_segment");
CREATE INDEX core_stock_claims_by_second
    ON core_stock_claims ("second_segment");
