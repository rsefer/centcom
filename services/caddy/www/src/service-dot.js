// A card's status dot, from the application reachability checks the dashboard
// already polls. Returns null for cards that are not a checked service.
export function serviceDot(applicationStatus, service) {
	if (!service) {
		return null;
	}
	if (!applicationStatus) {
		return { state: 'unknown', label: 'Checking' };
	}
	if (applicationStatus.error) {
		return { state: 'unknown', label: 'Status unavailable' };
	}
	const result = applicationStatus.applications[service];
	if (!result) {
		return { state: 'unknown', label: 'Not checked' };
	}
	return result.ok
		? { state: 'ok', label: `Reachable (HTTP ${result.status})` }
		: { state: 'down', label: `Check failed${result.error ? `: ${result.error}` : ''}` };
}
