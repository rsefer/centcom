import assert from 'node:assert/strict';
import { test } from 'node:test';
import { diskStatus } from './disk-status.js';

test('flags a disk at 85% or more', () => {
	assert.equal(diskStatus({ percent: 84.9, free_bytes: 5e9 }).state, 'ok');
	assert.equal(diskStatus({ percent: 85, free_bytes: 5e9 }).state, 'high');
});

test('does not flag a drive that is meant to fill', () => {
	assert.equal(diskStatus({ percent: 99, fills: true }).state, 'ok');
});

test('shows use and free space', () => {
	assert.equal(diskStatus({ percent: 41.6, free_bytes: 12.34e9 }).detail, '42% used, 12.3 GB free');
	assert.equal(diskStatus({ percent: 41.6 }).detail, '42% used');
});

test('reports a missing or unreadable measurement as unknown', () => {
	assert.equal(diskStatus(undefined).state, 'unknown');
	assert.equal(diskStatus({ error: 'boom' }).detail, 'Disk usage unreadable');
});
