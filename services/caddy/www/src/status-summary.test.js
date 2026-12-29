import assert from 'node:assert/strict';
import { test } from 'node:test';
import { statusSummary } from './status-summary.js';

const services = ['rss', 'pihole', 'gym'];
const up = { rss: { ok: true }, pihole: { ok: true }, gym: { ok: true } };

test('leads with the number of problems', () => {
	const status = { hosts: [{}, { error: 'unreachable' }, {}] };
	assert.equal(statusSummary(status, { applications: { ...up, pihole: { ok: false } } }, services), '2 problems');
	assert.equal(statusSummary(status, { applications: up }, services), '1 problem');
	assert.equal(statusSummary({ hosts: [{}] }, { error: 'unavailable' }, services), '1 problem');
});

test('counts reachable systems and applications when nothing is wrong', () => {
	assert.equal(statusSummary({ hosts: [{}, {}] }, { applications: up }, services),
		'2 of 2 systems reachable · 3 of 3 applications reachable');
});

test('shows checks still running without inventing counts', () => {
	assert.equal(statusSummary(null, null, services), 'Checking systems · Checking applications');
	assert.equal(statusSummary({ hosts: [{}, { pending: true }] }, null, services),
		'Checking systems · Checking applications');
});
