const RESOLVERS = [
	{ key: 'primary', name: 'Primary' },
	{ key: 'secondary', name: 'Secondary' },
];

// Condenses each host's view of the two Pi-hole resolvers into one state per
// resolver, plus which proxy DNS currently points at. A resolver is down when any
// reachable host fails to get an answer from it.
export function dnsSummary(status) {
	if (!status) {
		return null;
	}
	const reporting = status.hosts.filter(({ data }) => data?.dns);
	if (reporting.length === 0 && status.hosts.some(({ pending }) => pending)) {
		return null;
	}
	const resolvers = RESOLVERS.map(({ key, name }) => {
		const results = reporting.map(({ host, data }) => ({ host, result: data.dns[key] })).filter(({ result }) => result);
		if (results.length === 0) {
			return { name, state: 'unknown', detail: 'No host reported' };
		}
		const failed = results.filter(({ result }) => !result.ok);
		return failed.length === 0
			? { name, state: 'ok', detail: 'Responding' }
			: { name, state: 'down', detail: failed.map(({ host, result }) => `${host}: ${result.error ?? 'failed'}`).join('; ') };
	});
	const proxies = reporting.flatMap(({ data }) => Object.values(data.dns)).filter(({ ok, proxy }) => ok && proxy).map(({ proxy }) => proxy);
	return { resolvers, proxy: proxies.includes('standby') ? 'standby' : proxies.length ? 'primary' : null };
}
