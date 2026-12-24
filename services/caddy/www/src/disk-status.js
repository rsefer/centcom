// Matches alert-watch.py's DISK_WARN_PERCENT, so the badge and the email agree.
const DISK_WARN_PERCENT = 85;

export function diskStatus(disk) {
	if (disk?.error) {
		return { state: 'unknown', detail: 'Disk usage unreadable' };
	}
	if (!Number.isFinite(disk?.percent)) {
		return { state: 'unknown', detail: 'Disk usage unavailable' };
	}
	const free = Number.isFinite(disk.free_bytes) ? `, ${(disk.free_bytes / 1e9).toFixed(1)} GB free` : '';
	return {
		state: disk.percent >= DISK_WARN_PERCENT && !disk.fills ? 'high' : 'ok',
		detail: `${Math.round(disk.percent)}% used${free}`,
	};
}
