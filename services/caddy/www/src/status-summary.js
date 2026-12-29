import { problemCount } from './host-rows.js';

export function statusSummary(status, applicationStatus, services, now = Date.now()) {
	const { problems } = problemCount(status, applicationStatus, services, now);
	// Anything wrong matters more than how much answers.
	if (problems) {
		return `${problems} ${problems === 1 ? 'problem' : 'problems'}`;
	}
	const systems = status && !status.hosts.some(({ pending }) => pending)
		? `${status.hosts.length} of ${status.hosts.length} systems reachable`
		: 'Checking systems';
	const applications = !applicationStatus
		? 'Checking applications'
		: `${services.filter((service) => applicationStatus.applications[service]?.ok).length} of ${services.length} applications reachable`;
	return `${systems} · ${applications}`;
}
