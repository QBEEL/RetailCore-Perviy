CREATE TABLE payments_maintenance (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    enabled BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO payments_maintenance DEFAULT VALUES;
