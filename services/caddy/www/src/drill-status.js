const DRILL_MAX_AGE_MS = 45 * 24 * 60 * 60 * 1000;

export function drillStatus(drill, now = Date.now()) {
	if (drill?.error) {
		return { state: 'unknown', detail: 'Drill marker unreadable' };
	}
	if (drill?.ok == null) {
		return { state: 'unknown', detail: 'No drill recorded yet' };
	}
	const passed = Date.parse(drill.ok_time);
	const detail = Number.isFinite(passed)
		? `Last pass ${new Date(passed).toLocaleDateString()}`
		: 'Never passed';
	if (!drill.ok) {
		return { state: 'failed', detail };
	}
	if (!Number.isFinite(passed) || passed > now) {
		return { state: 'unknown', detail: 'Invalid drill timestamp' };
	}
	return { state: now - passed > DRILL_MAX_AGE_MS ? 'overdue' : 'current', detail };
}
