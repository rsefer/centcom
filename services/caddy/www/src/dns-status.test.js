import assert from 'node:assert/strict';
import { test } from 'node:test';
import { dnsSummary } from './dns-status.js';

const host = (name, dns) => ({ host: name, data: { dns } });
const up = (proxy = 'primary') => ({ ok: true, proxy });

test('is unknown until the first status result arrives', () => {
	assert.equal(dnsSummary(null), null);
});

test('reports both resolvers up and the primary proxy', () => {
	const summary = dnsSummary({ hosts: [host('northcom', { primary: up(), secondary: up() }), host('southcom', { primary: up(), secondary: up() })] });
	assert.deepEqual(summary.resolvers.map(({ state }) => state), ['ok', 'ok']);
	assert.equal(summary.proxy, 'primary');
});

test('marks a resolver down when any reporting host fails, naming the host', () => {
	const summary = dnsSummary({ hosts: [
		host('northcom', { primary: up(), secondary: up() }),
		host('southcom', { primary: up(), secondary: { ok: false, error: 'timed out' } }),
	] });
	assert.equal(summary.resolvers[0].state, 'ok');
	assert.equal(summary.resolvers[1].state, 'down');
	assert.equal(summary.resolvers[1].detail, 'southcom: timed out');
});

test('reports the standby proxy when DNS points there', () => {
	const summary = dnsSummary({ hosts: [host('northcom', { primary: up('standby'), secondary: up('standby') })] });
	assert.equal(summary.proxy, 'standby');
});

test('ignores unreachable hosts and shows unknown when none report', () => {
	const summary = dnsSummary({ hosts: [{ host: 'northcom', error: 'Agent unreachable' }] });
	assert.deepEqual(summary.resolvers.map(({ state }) => state), ['unknown', 'unknown']);
	assert.equal(summary.proxy, null);
	const partial = dnsSummary({ hosts: [{ host: 'northcom', error: 'x' }, host('southcom', { primary: up(), secondary: up() })] });
	assert.deepEqual(partial.resolvers.map(({ state }) => state), ['ok', 'ok']);
});
