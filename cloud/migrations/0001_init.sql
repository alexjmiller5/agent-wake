-- One row per managed wake. `body` is the whole record the Mac client reads and writes;
-- the other columns are copies of its fields, kept for filtering.
CREATE TABLE wakes (
	id TEXT PRIMARY KEY,
	host TEXT NOT NULL,
	agent TEXT,
	session TEXT,
	phase TEXT,
	version INTEGER NOT NULL,
	updated_at INTEGER NOT NULL,
	body TEXT NOT NULL
);
CREATE INDEX wakes_host ON wakes (host, phase);
CREATE INDEX wakes_owner ON wakes (agent, session);

-- One token per Mac. Only the hash is stored.
CREATE TABLE clients (
	token_hash TEXT PRIMARY KEY,
	name TEXT NOT NULL,
	created_at INTEGER NOT NULL,
	revoked_at INTEGER
);

-- When each Mac's worker last asked for its wakes.
CREATE TABLE hosts (
	name TEXT PRIMARY KEY,
	seen_at INTEGER NOT NULL
);
