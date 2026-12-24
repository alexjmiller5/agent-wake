import { Database } from 'bun:sqlite';
import { beforeEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import worker, { prune } from '../src/index.js';

const TOKEN = 'mini-token';
const HASH = '1f8c0b1bb2e7d5bdf4c0cd4b2b1d6c8d';
let env;
let sqlite;

/** D1's prepared-statement surface over real SQLite, so the real SQL runs. */
function d1() {
	sqlite = new Database(':memory:');
	sqlite.exec(readFileSync(new URL('../migrations/0001_init.sql', import.meta.url), 'utf8'));
	const prepare = (sql) => ({
		bind: (...args) => ({
			all: async () => ({ results: sqlite.query(sql).all(...args) }),
			run: async () => ({ meta: { changes: sqlite.query(sql).run(...args).changes } })
		})
	});
	return { prepare, batch: async (statements) => Promise.all(statements.map((s) => s.run())) };
}

async function call(method, path, body, token = TOKEN) {
	const response = await worker.fetch(
		new Request(`https://wake.test${path}`, {
			method,
			headers: token ? { authorization: `Bearer ${token}` } : {},
			body: body === undefined ? undefined : JSON.stringify(body)
		}),
		env
	);
	return { status: response.status, ...(await response.json()) };
}

const job = (id, extra = {}) => ({
	id,
	host: 'mini',
	agent: 'claude',
	agent_session: 's1',
	phase: 'waiting',
	env: { PATH: '/bin' },
	...extra
});

beforeEach(async () => {
	env = { DB: d1() };
	const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(TOKEN));
	const hash = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
	sqlite.query('INSERT INTO clients (token_hash, name, created_at) VALUES (?, ?, 1)').run(hash, 'mini');
	sqlite
		.query('INSERT INTO clients (token_hash, name, created_at, revoked_at) VALUES (?, ?, 1, 2)')
		.run(HASH, 'old');
});

test('a request without a live token is refused, the health page is open', async () => {
	expect((await call('GET', '/v1/wakes', undefined, null)).status).toBe(401);
	expect((await call('GET', '/v1/wakes', undefined, 'wrong')).status).toBe(401);
	expect((await call('GET', '/health', undefined, null)).ok).toBe(true);
});

test('a wake is created once and replaced only by a writer holding its version', async () => {
	expect(await call('PUT', '/v1/wakes/aaaaaaaa', { v: 0, job: job('aaaaaaaa') })).toMatchObject({
		status: 200,
		v: 1
	});
	expect(await call('PUT', '/v1/wakes/aaaaaaaa', { v: 0, job: job('aaaaaaaa') })).toMatchObject({
		status: 409,
		v: 1
	});
	const ready = job('aaaaaaaa', { phase: 'ready' });
	expect(await call('PUT', '/v1/wakes/aaaaaaaa', { v: 1, job: ready })).toMatchObject({ status: 200, v: 2 });
	expect(await call('PUT', '/v1/wakes/aaaaaaaa', { v: 1, job: job('aaaaaaaa') })).toMatchObject({
		status: 409,
		v: 2
	});
	expect(await call('GET', '/v1/wakes/aaaaaaaa')).toMatchObject({ v: 2, job: ready });
	expect((await call('GET', '/v1/wakes/bbbbbbbb')).status).toBe(404);
	expect((await call('PUT', '/v1/wakes/bbbbbbbb', { v: 5, job: job('bbbbbbbb') })).status).toBe(409);
});

test('a malformed write is refused', async () => {
	for (const body of [
		null,
		{ v: 0 },
		{ v: -1, job: job('aaaaaaaa') },
		{ v: 0, job: job('bbbbbbbb') },
		{ v: 0, job: job('aaaaaaaa', { host: '' }) },
		{ v: 0, job: job('aaaaaaaa', { say: 'x'.repeat(100_001) }) }
	])
		expect((await call('PUT', '/v1/wakes/aaaaaaaa', body)).status).toBe(400);
	expect((await call('GET', '/v1/wakes')).wakes).toEqual([]);
});

test('listings filter by host, conversation and phase, and can leave out the environment', async () => {
	await call('PUT', '/v1/wakes/aaaaaaaa', { v: 0, job: job('aaaaaaaa') });
	await call('PUT', '/v1/wakes/bbbbbbbb', {
		v: 0,
		job: job('bbbbbbbb', { host: 'laptop', agent_session: 's2' })
	});
	await call('PUT', '/v1/wakes/cccccccc', { v: 0, job: job('cccccccc', { phase: 'queued' }) });
	const ids = async (query) => (await call('GET', `/v1/wakes?${query}`)).wakes.map((w) => w.job.id);
	expect(await ids('')).toEqual(['aaaaaaaa', 'bbbbbbbb', 'cccccccc']);
	expect(await ids('host=laptop')).toEqual(['bbbbbbbb']);
	expect(await ids('agent=claude&session=s1')).toEqual(['aaaaaaaa', 'cccccccc']);
	expect(await ids('session=s1&phases=waiting,ready')).toEqual(['aaaaaaaa']);
	expect((await call('GET', '/v1/wakes?host=laptop')).wakes[0].job.env).toEqual({ PATH: '/bin' });
	expect((await call('GET', '/v1/wakes?host=laptop&slim=1')).wakes[0].job.env).toBeUndefined();
});

test('a sync returns only what the worker does not hold and reports what left', async () => {
	await call('PUT', '/v1/wakes/aaaaaaaa', { v: 0, job: job('aaaaaaaa') });
	await call('PUT', '/v1/wakes/bbbbbbbb', { v: 0, job: job('bbbbbbbb', { phase: 'sending' }) });
	await call('PUT', '/v1/wakes/cccccccc', { v: 0, job: job('cccccccc', { phase: 'acknowledged' }) });
	await call('PUT', '/v1/wakes/dddddddd', { v: 0, job: job('dddddddd', { host: 'laptop' }) });
	const first = await call('POST', '/v1/sync', { host: 'mini' });
	expect(first.changed.map((w) => w.job.id).sort()).toEqual(['aaaaaaaa', 'bbbbbbbb']);
	expect(first.gone).toEqual([]);
	await call('PUT', '/v1/wakes/aaaaaaaa', { v: 1, job: job('aaaaaaaa', { phase: 'ready' }) });
	await call('PUT', '/v1/wakes/bbbbbbbb', { v: 1, job: job('bbbbbbbb', { phase: 'queued' }) });
	const next = await call('POST', '/v1/sync', { host: 'mini', known: { aaaaaaaa: 1, bbbbbbbb: 1 } });
	expect(next.changed).toEqual([{ v: 2, job: job('aaaaaaaa', { phase: 'ready' }) }]);
	expect(next.gone).toEqual(['bbbbbbbb']);
	expect(await call('POST', '/v1/sync', { host: 'mini', known: { aaaaaaaa: 2 } })).toMatchObject({
		changed: [],
		gone: []
	});
	expect((await call('POST', '/v1/sync', {})).status).toBe(400);
});

test('a sync saves check times without a new version, only for the wake the worker holds', async () => {
	await call('PUT', '/v1/wakes/aaaaaaaa', { v: 0, job: job('aaaaaaaa') });
	await call('PUT', '/v1/wakes/dddddddd', { v: 0, job: job('dddddddd', { host: 'laptop' }) });
	const touch = {
		aaaaaaaa: { checked_at: 50, next_check: 65, phase: 'ready', env: 'x' },
		dddddddd: { checked_at: 50 }
	};
	const result = await call('POST', '/v1/sync', { host: 'mini', known: { aaaaaaaa: 1, dddddddd: 1 }, touch });
	expect(result.changed).toEqual([]);
	expect(await call('GET', '/v1/wakes/aaaaaaaa')).toMatchObject({
		v: 1,
		job: job('aaaaaaaa', { checked_at: 50, next_check: 65 })
	});
	expect((await call('GET', '/v1/wakes/dddddddd')).job.checked_at).toBeUndefined();
	// A stale version means someone else wrote the wake: leave it alone.
	await call('POST', '/v1/sync', {
		host: 'mini',
		known: { aaaaaaaa: 7 },
		touch: { aaaaaaaa: { checked_at: 99 } }
	});
	expect((await call('GET', '/v1/wakes/aaaaaaaa')).job.checked_at).toBe(50);
});

test('each sync records when the Mac was last seen', async () => {
	await call('POST', '/v1/sync', { host: 'mini' });
	const { hosts } = await call('GET', '/v1/hosts');
	expect(hosts.map((h) => h.name)).toEqual(['mini']);
	expect(hosts[0].seen_at).toBeGreaterThan(Date.now() - 5000);
});

test('finished wakes are removed after 30 days, open and uncertain ones never', async () => {
	const old = Date.now() - 31 * 86_400_000;
	for (const [id, phase] of [
		['aaaaaaaa', 'acknowledged'],
		['bbbbbbbb', 'waiting'],
		['cccccccc', 'uncertain'],
		['dddddddd', 'queued']
	])
		await call('PUT', `/v1/wakes/${id}`, { v: 0, job: job(id, { phase }) });
	sqlite.query("UPDATE wakes SET updated_at = ? WHERE id != 'dddddddd'").run(old);
	expect(await prune(env.DB, Date.now())).toBe(1);
	expect((await call('GET', '/v1/wakes')).wakes.map((w) => w.job.id)).toEqual([
		'bbbbbbbb',
		'cccccccc',
		'dddddddd'
	]);
});
