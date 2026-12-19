import assert from 'node:assert/strict';
import { test } from 'node:test';
import { drillStatus } from './drill-status.js';

const now = Date.parse('2026-12-18T12:00:00Z');
const day = 24 * 60 * 60 * 1000;
const drill = (ago, ok = true) => ({ ok, ok_time: new Date(now - ago).toISOString() });

test('marks a passing drill overdue only after 45 days', () => {
	assert.equal(drillStatus(drill(45 * day), now).state, 'current');
	assert.equal(drillStatus(drill(45 * day + 1), now).state, 'overdue');
});

test('a failing latest run is reported even when an older one passed', () => {
	const result = drillStatus(drill(2 * day, false), now);
	assert.equal(result.state, 'failed');
	assert.match(result.detail, /Last pass/);
	assert.equal(drillStatus({ ok: false, ok_time: null }, now).detail, 'Never passed');
});

test('reports a missing, unreadable or future drill as unknown', () => {
	assert.equal(drillStatus({ ok: null }, now).state, 'unknown');
	assert.equal(drillStatus(undefined, now).state, 'unknown');
	assert.equal(drillStatus({ ok: null, error: 'bad' }, now).detail, 'Drill marker unreadable');
	assert.equal(drillStatus({ ok: true, ok_time: null }, now).state, 'unknown');
	assert.equal(drillStatus(drill(-1), now).state, 'unknown');
});
