const IMAGES_MAX_AGE_MS = 10 * 24 * 60 * 60 * 1000;

// The weekly image check (check-images.py --local) leaves a count and the lines it emailed.
// Being behind is worth a look, not a problem, so it is a warning and never counts as one.
export function imagesStatus(images, now = Date.now()) {
	if (images?.error) {
		return { state: 'unknown', detail: 'Image check unreadable', lines: [] };
	}
	if (images?.time == null) {
		return { state: 'unknown', detail: 'No image check yet', lines: [] };
	}
	const checked = Date.parse(images.time);
	if (!Number.isFinite(checked) || checked > now) {
		return { state: 'unknown', detail: 'Invalid image check timestamp', lines: [] };
	}
	const date = new Date(checked).toLocaleDateString();
	const lines = images.behind ?? [];
	if (lines.length > 0) {
		return { state: 'behind', detail: `${lines.length} behind, checked ${date}`, lines };
	}
	if (now - checked > IMAGES_MAX_AGE_MS) {
		return { state: 'stale', detail: `Last checked ${date}`, lines: [] };
	}
	const unchecked = images.unchecked?.length ?? 0;
	if (unchecked > 0) {
		return { state: 'partial', detail: `${unchecked} could not be checked on ${date}`, lines: [] };
	}
	return { state: 'current', detail: `${images.checked ?? 0} images checked ${date}`, lines: [] };
}
