import { backupStatus } from './backup-status.js';
import { diskStatus } from './disk-status.js';
import { drillStatus } from './drill-status.js';
import { imagesStatus } from './images-status.js';
import { selfHealStatus } from './selfheal-status.js';

// One row per thing a host's status card shows. `state` is ok, warn, bad or unknown;
// `badge` is the short word for the state; `value`, when set, is shown in the badge instead.
const BACKUP = { current: ['ok', 'Current'], overdue: ['bad', 'Overdue'], unknown: ['unknown', 'Unknown'] };
const DRILL = { current: ['ok', 'Passing'], overdue: ['bad', 'Overdue'], failed: ['bad', 'Failed'], unknown: ['unknown', 'Unknown'] };
const IMAGES = { current: ['ok', 'Up to date'], behind: ['warn', 'Behind'], stale: ['warn', 'Not checked'], partial: ['warn', 'Partly checked'], unknown: ['unknown', 'Unknown'] };
const DISK = { ok: ['ok', 'OK'], high: ['bad', 'Nearly full'], unknown: ['unknown', 'Unknown'] };
const SELFHEAL = {
	ok: ['ok', 'Stable'],
	rebooted: ['warn', 'Rebooted <24h'],
	attention: ['bad', 'Needs attention'],
	unknown: ['unknown', 'Unknown'],
};
const DNS_NAMES = { primary: 'Primary DNS', secondary: 'Secondary DNS' };

function row(key, label, { detail, state: name }, table, extra) {
	const [state, badge] = table[name];
	return { key, label, detail, state, badge, ...extra };
}

export function hostRows(data, now = Date.now()) {
	const selfheal = selfHealStatus(data?.selfheal);
	const images = imagesStatus(data?.images, now);
	const behind = images.lines.length;
	const rows = [
		row('backup', 'Backup', backupStatus(data?.backup, now), BACKUP),
		row('drill', 'Restore drill', drillStatus(data?.drill, now), DRILL),
		row('disk', 'Disk', diskStatus(data?.disk), DISK,
			data?.disk?.percent >= 0 ? { value: `${Math.round(data.disk.percent)}% used` } : {}),
		row('images', 'Images', images, IMAGES, { events: images.lines, ...(behind ? { value: `${behind} behind` } : {}) }),
		row('selfheal', 'Self-heal', selfheal, SELFHEAL, { events: selfheal.events.slice(-3) }),
	];
	for (const disk of data?.disks ?? []) {
		const usage = diskStatus(disk);
		rows.push(disk.mounted
			? row(`disk-${disk.name}`, disk.label, usage, DISK,
				disk.percent >= 0 ? { value: `${Math.round(disk.percent)}% used` } : {})
			: { key: `disk-${disk.name}`, label: disk.label, detail: 'Check the drive\'s power and cable', state: 'bad', badge: 'Not mounted' });
	}
	for (const { name, label, ok, error } of data?.ssh ?? []) {
		rows.push({
			key: `ssh-${name}`,
			label,
			detail: ok ? 'Answering SSH' : error ?? 'Failed',
			state: ok ? 'ok' : 'bad',
			badge: ok ? 'OK' : 'Down',
		});
	}
	for (const [name, result] of Object.entries(data?.dns ?? {})) {
		rows.push({
			key: `dns-${name}`,
			label: DNS_NAMES[name] ?? name,
			detail: result.ok ? `Responding${result.proxy ? `, ${result.proxy} proxy` : ''}` : result.error ?? 'Failed',
			state: result.ok ? 'ok' : 'bad',
			badge: result.ok ? 'OK' : 'Failed',
		});
	}
	return rows;
}

// Counts what is wrong, and what could not be told, across the page. `ready` is false until every check has answered once.
export function problemCount(status, applicationStatus, services, now = Date.now()) {
	let problems = 0;
	let unknown = 0;
	const hosts = status?.hosts ?? [];
	for (const { error, data } of hosts.filter(({ pending }) => !pending)) {
		const rows = error ? [] : hostRows(data, now);
		problems += error ? 1 : rows.filter(({ state }) => state === 'bad').length;
		unknown += rows.filter(({ state }) => state === 'unknown').length;
	}
	if (applicationStatus?.error) {
		problems += 1;
	} else if (applicationStatus) {
		problems += services.filter((service) => applicationStatus.applications[service]?.ok === false).length;
		unknown += services.filter((service) => !applicationStatus.applications[service]).length;
	}
	return { problems, unknown, ready: Boolean(status && applicationStatus) && !hosts.some(({ pending }) => pending) };
}
