-- A reservation is visible in quota, but its bytes aren't available to the
-- browser until the source and destination have both been checked.
CREATE TABLE remote_incoming(
    plan INTEGER PRIMARY KEY REFERENCES remote_plans(id) ON DELETE CASCADE,
    upload INTEGER UNIQUE NOT NULL REFERENCES uploads(id) ON DELETE CASCADE
);

-- Normal jobs keep a single mapping per source. Independent copies have
-- their own immutable set of receipts, identified by the dispatch run.
CREATE TABLE remote_marks(
    plan INTEGER NOT NULL REFERENCES remote_plans(id) ON DELETE CASCADE,
    batch TEXT NOT NULL, source TEXT NOT NULL, dest TEXT NOT NULL,
    hash TEXT NOT NULL, node INTEGER NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY(plan,batch,source)
);

CREATE TABLE remote_copies(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    plan INTEGER NOT NULL REFERENCES remote_plans(id) ON DELETE CASCADE,
    run TEXT NOT NULL, root TEXT NOT NULL,
    complete INTEGER NOT NULL DEFAULT 0,
    node INTEGER NOT NULL DEFAULT 0, rev INTEGER NOT NULL DEFAULT 0,
    UNIQUE (plan,run)
);

-- Keep a destination across retries, including on a lost acknowledgement
-- for an alternate name. Earlier paths may themselves change on retry.
CREATE TABLE remote_puts(
    plan INTEGER NOT NULL REFERENCES remote_plans(id) ON DELETE CASCADE,
    source TEXT NOT NULL, dest TEXT NOT NULL, hash TEXT NOT NULL,
    PRIMARY KEY(plan,source)
);
