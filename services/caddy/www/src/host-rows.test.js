import assert from 'node:assert/strict';
import { test } from 'node:test';
import { hostRows, problemCount } from './host-rows.js';

const now = Date.parse('2026-12-18T12:00:00Z');
const hour = 60 * 60 * 1000;
const healthy = () => ({
	backup: { last_success: new Date(now - hour).toISOString(), offsite: true },
	drill: { ok: true, ok_time: new Date(now - hour).toISOString() },
	disk: { percent: 40, free_bytes: 30e9 },
	images: { time: new Date(now - hour).toISOString(), checked: 10, behind: [] },
	selfheal: { uptime_seconds: 5 * 86400, events: ['a', 'b', 'c', 'd'] },
	dns: { primary: { ok: true, proxy: 'primary' }, secondary: { ok: true } },
});
const byKey = (rows) => Object.fromEntries(rows.map((r) => [r.key, r]));

test('a healthy host has a row per check, all ok, in a fixed order', () => {
	const rows = hostRows(healthy(), now);
	assert.deepEqual(rows.map((r) => r.key), ['backup', 'drill', 'disk', 'images', 'selfheal', 'dns-primary', 'dns-secondary']);
	assert.ok(rows.every((r) => r.state === 'ok'));
	assert.equal(byKey(rows)['dns-primary'].detail, 'Responding, primary proxy');
	assert.equal(byKey(rows)['dns-secondary'].detail, 'Responding');
});

test('keeps the last three self-heal events and flags a recent reboot as a warning', () => {
	const data = healthy();
	data.selfheal.uptime_seconds = 600;
	const selfheal = byKey(hostRows(data, now)).selfheal;
	assert.deepEqual(selfheal.events, ['b', 'c', 'd']);
	assert.equal(selfheal.state, 'warn');
});

test('maps overdue, failed, full and failing checks to bad', () => {
	const data = healthy();
	data.backup.last_success = new Date(now - 49 * hour).toISOString();
	data.drill.ok = false;
	data.disk.percent = 90;
	data.dns.secondary = { ok: false, error: 'timeout' };
	const rows = byKey(hostRows(data, now));
	assert.deepEqual(['backup', 'drill', 'disk', 'dns-secondary'].map((k) => rows[k].state), ['bad', 'bad', 'bad', 'bad']);
	assert.equal(rows['dns-secondary'].detail, 'timeout');
});

test('missing data is unknown, never an error', () => {
	const rows = hostRows({}, now);
	assert.deepEqual(rows.map((r) => r.key), ['backup', 'drill', 'disk', 'images', 'selfheal']);
	assert.ok(rows.every((r) => r.state === 'unknown'));
});

test('images that are behind are a warning and never counted as a problem', () => {
	const data = healthy();
	data.images.behind = ['vaultwarden/server: pinned 1.37.5, upstream has 1.38.0'];
	const images = byKey(hostRows(data, now)).images;
	assert.equal(images.state, 'warn');
	assert.deepEqual(images.events, data.images.behind);
	assert.deepEqual(problemCount({ hosts: [{ host: 'a', data }] }, { applications: {} }, [], now), { problems: 0, unknown: 0, ready: true });
});

test('counts bad rows, unreachable hosts and failing applications', () => {
	const bad = healthy();
	bad.disk.percent = 95;
	const status = { hosts: [{ host: 'a', data: healthy() }, { host: 'b', data: bad }, { host: 'c', error: 'timeout' }] };
	const applications = { applications: { rss: { ok: true }, go: { ok: false }, ha: undefined } };
	assert.deepEqual(problemCount(status, applications, ['rss', 'go', 'ha'], now), { problems: 3, unknown: 1, ready: true });
});

test('counts checks and applications that could not be told', () => {
	const data = { ...healthy(), drill: undefined };
	const result = problemCount({ hosts: [{ host: 'a', data }] }, { applications: {} }, ['rss'], now);
	assert.deepEqual(result, { problems: 0, unknown: 2, ready: true });
});

test('is not ready until both checks answered, and an unavailable application check is one problem', () => {
	const status = { hosts: [{ host: 'a', data: healthy() }] };
	assert.deepEqual(problemCount(status, null, [], now), { problems: 0, unknown: 0, ready: false });
	assert.deepEqual(problemCount(null, { error: 'HTTP 500' }, [], now), { problems: 1, unknown: 0, ready: false });
	assert.deepEqual(problemCount(status, { error: 'HTTP 500' }, [], now), { problems: 1, unknown: 0, ready: true });
});

test('extra drives show their use, and one that is not mounted is a problem', () => {
	const data = { ...healthy(), disks: [
		{ name: 'a', label: 'Drive A', mounted: true, percent: 41.6, free_bytes: 2e12 },
		{ name: 'b', label: 'Drive B', mounted: false },
	] };
	const rows = byKey(hostRows(data, now));
	assert.equal(rows['disk-a'].value, '42% used');
	assert.equal(rows['disk-b'].state, 'bad');
	assert.equal(rows['disk-b'].badge, 'Not mounted');
});

test('an SSH server has a row, and one that is down is a problem', () => {
	const data = { ...healthy(), ssh: [{ name: 'dev', label: 'Dev', ok: true }] };
	assert.equal(byKey(hostRows(data, now))['ssh-dev'].state, 'ok');
	data.ssh = [{ name: 'dev', label: 'Dev', ok: false, error: 'timed out' }];
	const dev = byKey(hostRows(data, now))['ssh-dev'];
	assert.deepEqual([dev.state, dev.badge, dev.detail], ['bad', 'Down', 'timed out']);
	assert.equal(problemCount({ hosts: [{ host: 'a', data }] }, { applications: {} }, [], now).problems, 1);
});
