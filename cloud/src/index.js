// Agent Wake's store: every managed wake lives here, and each Mac's worker asks
// for the ones it hosts. Writes carry the version they replace, so two writers
// never silently overwrite each other.

const DAY = 86_400_000;
const ACTIVE = ['waiting', 'ready', 'sending'];
const FINISHED = ['acknowledged', 'cancelled', 'closed', 'missing', 'superseded', 'queued'];
const TOUCHABLE = ['checked_at', 'next_check', 'last_ok_at'];
const KEEP_DAYS = 30;
const MAX_BODY = 100_000;

const reply = (body, status = 200) => Response.json(body, { status });
const marks = (list) => list.map(() => '?').join(',');
const all = async (db, sql, ...args) =>
	(
		await db
			.prepare(sql)
			.bind(...args)
			.all()
	).results;
const run = async (db, sql, ...args) =>
	(
		await db
			.prepare(sql)
			.bind(...args)
			.run()
	).meta.changes;
const row = (r) => ({ v: r.version, job: JSON.parse(r.body) });
const text = (value) => (typeof value === 'string' ? value : null);

async function sha256(value) {
	const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
	return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

async function client(request, db) {
	const token = /^Bearer (\S+)$/.exec(request.headers.get('authorization') ?? '')?.[1];
	if (!token) return null;
	const hash = await sha256(token);
	return (await all(db, 'SELECT name FROM clients WHERE token_hash = ? AND revoked_at IS NULL', hash))[0];
}

async function list(db, query) {
	const where = [];
	const args = [];
	for (const [param, column] of [
		['host', 'host'],
		['agent', 'agent'],
		['session', 'session']
	]) {
		if (query.has(param)) {
			where.push(`${column} = ?`);
			args.push(query.get(param));
		}
	}
	if (query.has('phases')) {
		const phases = query.get('phases').split(',');
		where.push(`phase IN (${marks(phases)})`);
		args.push(...phases);
	}
	// The environment is most of a record and listings rarely need it.
	const body = query.has('slim') ? "json_remove(body, '$.env')" : 'body';
	const sql = `SELECT version, ${body} AS body FROM wakes ${where.length ? 'WHERE ' + where.join(' AND ') : ''} ORDER BY id`;
	return { wakes: (await all(db, sql, ...args)).map(row) };
}

async function put(db, id, input, now) {
	const { v, job } = input ?? {};
	const body = JSON.stringify(job ?? null);
	if (!Number.isInteger(v) || v < 0 || !job || typeof job !== 'object' || job.id !== id)
		return reply({ error: 'send {v, job} with the job carrying this ID' }, 400);
	if (typeof job.host !== 'string' || !job.host || body.length > MAX_BODY)
		return reply({ error: 'the job needs a host and must stay under 100 kB' }, 400);
	const columns = [job.host, text(job.agent), text(job.agent_session), text(job.phase), now, body];
	const changed = v
		? await run(
				db,
				'UPDATE wakes SET host = ?, agent = ?, session = ?, phase = ?, updated_at = ?, body = ?, version = version + 1 WHERE id = ? AND version = ?',
				...columns,
				id,
				v
			)
		: await run(
				db,
				'INSERT INTO wakes (host, agent, session, phase, updated_at, body, id, version) VALUES (?, ?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO NOTHING',
				...columns,
				id
			);
	if (changed) return reply({ v: v + 1 });
	const current = (await all(db, 'SELECT version FROM wakes WHERE id = ?', id))[0];
	return reply({ error: 'the wake changed since it was read', v: current?.version ?? 0 }, 409);
}

/** One worker round: record that the Mac is alive, save its check times, return what changed. */
async function sync(db, input, now) {
	const { host, known = {}, touch = {} } = input ?? {};
	if (typeof host !== 'string' || !host) return reply({ error: 'send {host}' }, 400);
	await run(
		db,
		'INSERT INTO hosts (name, seen_at) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET seen_at = excluded.seen_at',
		host,
		now
	);
	const touches = Object.entries(touch)
		.slice(0, 200)
		.map(([id, times]) => [
			id,
			Object.fromEntries(
				Object.entries(times ?? {}).filter(([k, t]) => TOUCHABLE.includes(k) && typeof t === 'number')
			)
		])
		.filter(([id, times]) => Number.isInteger(known[id]) && Object.keys(times).length);
	if (touches.length)
		await db.batch(
			touches.map(([id, times]) =>
				db
					.prepare('UPDATE wakes SET body = json_patch(body, ?) WHERE id = ? AND host = ? AND version = ?')
					.bind(JSON.stringify(times), id, host, known[id])
			)
		);
	const live = await all(
		db,
		`SELECT id, version FROM wakes WHERE host = ? AND phase IN (${marks(ACTIVE)})`,
		host,
		...ACTIVE
	);
	const stale = live.filter((r) => known[r.id] !== r.version).map((r) => r.id);
	const changed = [];
	for (let i = 0; i < stale.length; i += 50) {
		const ids = stale.slice(i, i + 50);
		changed.push(
			...(await all(db, `SELECT version, body FROM wakes WHERE id IN (${marks(ids)})`, ...ids)).map(row)
		);
	}
	const ids = new Set(live.map((r) => r.id));
	return reply({ changed, gone: Object.keys(known).filter((id) => !ids.has(id)) });
}

async function api(request, url, db, now) {
	const route = `${request.method} ${url.pathname}`;
	const id = /^\/v1\/wakes\/([0-9a-f]{8})$/.exec(url.pathname)?.[1];
	const input = ['PUT', 'POST'].includes(request.method) ? await request.json().catch(() => null) : null;
	if (route === 'GET /v1/wakes') return reply(await list(db, url.searchParams));
	if (id && request.method === 'GET') {
		const found = (await all(db, 'SELECT version, body FROM wakes WHERE id = ?', id))[0];
		return found ? reply(row(found)) : reply({ error: 'no such wake' }, 404);
	}
	if (id && request.method === 'PUT') return put(db, id, input, now);
	if (route === 'POST /v1/sync') return sync(db, input, now);
	if (route === 'GET /v1/hosts')
		return reply({ hosts: await all(db, 'SELECT name, seen_at FROM hosts ORDER BY name') });
	return reply({ error: 'not found' }, 404);
}

export async function prune(db, now) {
	return run(
		db,
		`DELETE FROM wakes WHERE phase IN (${marks(FINISHED)}) AND updated_at < ?`,
		...FINISHED,
		now - KEEP_DAYS * DAY
	);
}

export default {
	async fetch(request, env) {
		const url = new URL(request.url);
		if (url.pathname === '/health') return reply({ ok: true });
		if (!(await client(request, env.DB))) return reply({ error: 'unauthorized' }, 401);
		return api(request, url, env.DB, Date.now());
	},
	async scheduled(_event, env) {
		await prune(env.DB, Date.now());
	}
};
