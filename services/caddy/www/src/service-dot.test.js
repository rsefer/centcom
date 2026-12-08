import assert from 'node:assert/strict';
import { test } from 'node:test';
import { serviceDot } from './service-dot.js';

const applications = { applications: { rss: { ok: true, status: 200 }, pihole: { ok: false, error: 'timeout' } } };

test('has no dot for cards that are not a checked service', () => {
	assert.equal(serviceDot(applications, undefined), null);
});

test('reports reachable, failed and unchecked services', () => {
	assert.deepEqual(serviceDot(applications, 'rss'), { state: 'ok', label: 'Reachable (HTTP 200)' });
	assert.deepEqual(serviceDot(applications, 'pihole'), { state: 'down', label: 'Check failed: timeout' });
	assert.deepEqual(serviceDot(applications, 'gym'), { state: 'unknown', label: 'Not checked' });
});

test('stays unknown while loading or when the checks are unavailable', () => {
	assert.deepEqual(serviceDot(null, 'rss'), { state: 'unknown', label: 'Checking' });
	assert.deepEqual(serviceDot({ error: 'HTTP 502' }, 'rss'), { state: 'unknown', label: 'Status unavailable' });
});
