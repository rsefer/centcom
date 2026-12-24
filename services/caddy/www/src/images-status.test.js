import assert from 'node:assert/strict';
import { test } from 'node:test';
import { imagesStatus } from './images-status.js';

const now = Date.parse('2026-12-18T12:00:00Z');
const day = 24 * 60 * 60 * 1000;
const check = (ago, behind = []) => ({ time: new Date(now - ago).toISOString(), checked: 12, behind });

test('a recent check with nothing behind is current', () => {
	const result = imagesStatus(check(day), now);
	assert.equal(result.state, 'current');
	assert.match(result.detail, /12 images checked/);
});

test('lists what is behind, even when the check is old', () => {
	const result = imagesStatus(check(30 * day, ['vaultwarden/server: pinned 1.37.5, upstream has 1.38.0']), now);
	assert.equal(result.state, 'behind');
	assert.match(result.detail, /^1 behind/);
	assert.equal(result.lines.length, 1);
});

test('a check older than 10 days means the weekly job stopped', () => {
	assert.equal(imagesStatus(check(10 * day), now).state, 'current');
	assert.equal(imagesStatus(check(10 * day + 1), now).state, 'stale');
});

test('a check that could not look everything up is only partial', () => {
	const result = imagesStatus({ ...check(day), unchecked: ['redis: no answer'] }, now);
	assert.equal(result.state, 'partial');
	assert.match(result.detail, /^1 could not be checked/);
});

test('reports a missing, unreadable or future check as unknown', () => {
	assert.equal(imagesStatus({ time: null }, now).state, 'unknown');
	assert.equal(imagesStatus(undefined, now).state, 'unknown');
	assert.equal(imagesStatus({ time: null, error: 'bad' }, now).detail, 'Image check unreadable');
	assert.equal(imagesStatus(check(-day), now).state, 'unknown');
});
