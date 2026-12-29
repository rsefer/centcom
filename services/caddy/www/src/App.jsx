import { Fragment, useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { dnsSummary } from './dns-status.js';
import { hostRows, problemCount } from './host-rows.js';
import { serviceDot } from './service-dot.js';
import { statusSummary } from './status-summary.js';
import './service-grid.css';
import registry from './services.json';
import {
	Box,
	Badge,
	Card,
	Container,
	Dialog,
	Flex,
	Grid,
	Heading,
	Kbd,
	Link,
	Separator,
	Text,
	TextField,
	Theme,
	VisuallyHidden,
} from '@radix-ui/themes';

// Hosts and services come from services.toml via `make generate`.
const configured = (group) => registry.services.filter((service) => service.group === group);

const TOOLS_SERVICES = configured('tools');
const HOME_SERVICES = configured('home');

const SYSTEM_SERVICES = [
	{ title: 'Tailscale Admin', icon: 'images/tailscale.svg', href: 'https://login.tailscale.com/admin/machines' },
	...configured('system'),
	{ title: 'Live status', icon: 'images/bell-dot.svg', href: '/live-status', status: true },
];

const SECTIONS = [
	{ title: 'Tools', items: TOOLS_SERVICES },
	{ title: 'Home', items: HOME_SERVICES },
	{ title: 'System / Network', items: SYSTEM_SERVICES },
].filter(({ items }) => items.length > 0);

const SERVICES = [...TOOLS_SERVICES, ...HOME_SERVICES, ...SYSTEM_SERVICES];
const STATUS_HOSTS = registry.hosts;
const STATUS_SERVICES = SERVICES.filter(({ service }) => service).map(({ service }) => service);

async function fetchHostStatus(host) {
	const controller = new AbortController();
	const timeout = setTimeout(() => controller.abort(), 15000);
	try {
		const response = await fetch(`/status/${host}`, { signal: controller.signal, cache: 'no-store' });
		if (!response.ok) {
			throw new Error(`HTTP ${response.status}`);
		}
		const data = await response.json();
		if (data.host !== host) {
			throw new Error('Unexpected status host');
		}
		return { host: data.host, data };
	} catch (error) {
		return { host, error: error.message };
	} finally {
		clearTimeout(timeout);
	}
}

async function fetchApplications() {
	const controller = new AbortController();
	const timeout = setTimeout(() => controller.abort(), 15000);
	try {
		const response = await fetch('/status/applications', { signal: controller.signal, cache: 'no-store' });
		if (!response.ok) {
			throw new Error(`HTTP ${response.status}`);
		}
		const data = await response.json();
		if (!data.applications || typeof data.applications !== 'object') {
			throw new Error('Invalid application status');
		}
		return { applications: data.applications };
	} catch (error) {
		return { error: error.message };
	} finally {
		clearTimeout(timeout);
	}
}

// Runs `refresh` now, every 30 seconds while the page is visible, and when it becomes visible again.
function usePolling(refresh) {
	useEffect(() => {
		let active = true;
		function run() {
			if (document.visibilityState !== 'hidden') {
				refresh(() => active);
			}
		}
		run();
		const timer = setInterval(run, 30000);
		document.addEventListener('visibilitychange', run);
		return () => {
			active = false;
			clearInterval(timer);
			document.removeEventListener('visibilitychange', run);
		};
	}, [refresh]);
}

// Each host is shown as soon as it answers, keeping its last answer while it is checked again.
function useHostStatus() {
	const [result, setResult] = useState(() => ({ hosts: STATUS_HOSTS.map((host) => ({ host, pending: true })) }));

	usePolling(useCallback(async (active) => {
		await Promise.all(STATUS_HOSTS.map(async (host) => {
			const next = await fetchHostStatus(host);
			if (active()) {
				setResult((previous) => ({ ...previous, hosts: previous.hosts.map((entry) => (entry.host === host ? next : entry)) }));
			}
		}));
		if (active()) {
			setResult((previous) => ({ ...previous, checkedAt: new Date() }));
		}
	}, []));

	return result;
}

function useApplicationStatus() {
	const [result, setResult] = useState(null);
	usePolling(useCallback(async (active) => {
		const next = await fetchApplications();
		if (active()) {
			setResult({ ...next, checkedAt: new Date() });
		}
	}, []));
	return result;
}

const BADGE_COLORS = { ok: 'green', warn: 'amber', bad: 'red', unknown: 'gray' };

// "2026-12-21 20:36:46 message" from the self-heal log, split for the table.
const EVENT_LINE = /^\d{4}-(\d\d)-(\d\d) (\d\d:\d\d):\d\d (.*)$/;
// "image:tag has a newer build ..." or "image: pinned 1.0, ..." from the image check.
const IMAGE_LINE = /^(.+?)(?:: | (?=has ))(.*)$/;

function DetailSection({ title, children }) {
	return (
		<section>
			<Text as="p" size="1" color="gray" weight="medium" className="status-heading">{title}</Text>
			{children}
		</section>
	);
}

function HostDetails({ rows }) {
	const images = rows.find(({ key }) => key === 'images')?.events ?? [];
	const events = rows.find(({ key }) => key === 'selfheal')?.events ?? [];
	return (
		<details className="status-details">
			<summary>Details</summary>
			<div className="status-sections">
				<DetailSection title="Checks">
					<dl className="status-list">
						{rows.map(({ key, label, detail, state }) => (
							<Fragment key={key}>
								<dt>{label}</dt>
								<dd className={state === 'bad' ? 'is-bad' : undefined}>{detail}</dd>
							</Fragment>
						))}
					</dl>
				</DetailSection>
				{images.length > 0 && (
					<DetailSection title="Image updates">
						<ul className="status-images">
							{images.map((line) => {
								const [, name, note] = line.match(IMAGE_LINE) ?? [null, line, ''];
								return (
									<li key={line}>
										<code>{name}</code>
										{note && <span>{note}</span>}
									</li>
								);
							})}
						</ul>
					</DetailSection>
				)}
				{events.length > 0 && (
					<DetailSection title="Recent events">
						<dl className="status-list">
							{events.map((line, index) => {
								const match = line.match(EVENT_LINE);
								return (
									<Fragment key={index}>
										<dt>{match ? `${match[1]}/${match[2]} ${match[3]}` : ''}</dt>
										<dd>{match ? match[4] : line}</dd>
									</Fragment>
								);
							})}
						</dl>
					</DetailSection>
				)}
			</div>
		</details>
	);
}

function StatusCard({ host, data, error, pending }) {
	const rows = error || pending ? [] : hostRows(data);
	return (
		<Card size="1">
			<Flex direction={{ initial: 'column', md: 'row' }} gap="3">
				<Flex className="status-host" direction={{ initial: 'row', md: 'column' }} justify={{ initial: 'between', md: 'start' }} align={{ initial: 'center', md: 'start' }} gap="2">
					<Heading as="h3" size="3">{host}</Heading>
					<Badge color={pending ? 'gray' : error ? 'red' : 'green'}>{pending ? 'Checking' : error ? 'Unreachable' : 'Reachable'}</Badge>
				</Flex>
				{pending ? null : error ? (
					<Text as="p" size="2" color="gray">Status unavailable: {error}</Text>
				) : (
					<div className="status-checks">
						{rows.map(({ key, label, detail, state, badge, value }) => (
							<div key={key}>
								<Text as="p" size="1" color="gray">{label}</Text>
								<Badge color={BADGE_COLORS[state]} size="2">{state === 'bad' ? badge : value ?? badge}</Badge>
								{state === 'bad' && <Text as="p" size="1" color="red">{detail}</Text>}
							</div>
						))}
					</div>
				)}
			</Flex>
			{rows.length > 0 && <HostDetails rows={rows} />}
		</Card>
	);
}

function Checked({ at, pending }) {
	return (
		<Text size="1" color="gray">
			{at ? `Checked ${at.toLocaleTimeString()}` : pending}
		</Text>
	);
}

function OperationalStatus({ status, applicationStatus }) {
	const { problems, unknown, ready } = problemCount(status, applicationStatus, STATUS_SERVICES);
	const applications = SERVICES.filter(({ service }) => service);
	return (
		<Box>
			<Flex justify="between" align="center" wrap="wrap" gap="2" mb="3">
				<Flex align="center" gap="3" wrap="wrap">
					<Heading as="h2" size="5">Live status</Heading>
					<Badge color={problems ? 'red' : !ready || unknown ? 'gray' : 'green'} size="2">
						{!ready && problems === 0 ? 'Checking' : problems ? `${problems} ${problems === 1 ? 'problem' : 'problems'}` : unknown ? `${unknown} unknown` : 'All normal'}
					</Badge>
					<Checked at={status.checkedAt} pending="Checking hosts..." />
				</Flex>
				<Flex gap="4">
					<Link href="/" size="2">Back to services</Link>
					<Link href={serviceHref({ service: 'beszel' })} size="2">Host metrics in Beszel</Link>
				</Flex>
			</Flex>

			<Grid columns="1" gap="2">
				{status.hosts.map((host) => <StatusCard key={host.host} {...host} />)}
			</Grid>

			<Flex justify="between" align="baseline" gap="2" mt="6" mb="2">
				<Heading as="h3" size="4">Applications</Heading>
				<Checked at={applicationStatus?.checkedAt} pending="Checking applications..." />
			</Flex>
			{applicationStatus?.error ? (
				<Text size="2" color="red">Application checks unavailable: {applicationStatus.error}</Text>
			) : (
				<Card size="2">
					<Grid columns={{ initial: '1', sm: '2', md: '3' }} gapX="6" gapY="1">
						{applications.map(({ title, service }) => {
							const result = applicationStatus?.applications[service];
							const state = !result ? 'unknown' : result.ok ? 'ok' : 'down';
							return (
								<div key={service} className="status-row status-app">
									<Flex align="center" gap="2">
										<StatusDot state={state} label={result ? (result.ok ? 'Reachable' : 'Check failed') : 'Unknown'} />
										<Text size="2" style={{ flex: 1 }}>{title}</Text>
										<Text size="1" color={result && !result.ok ? 'red' : 'gray'}>
											{!result ? '...' : result.ok ? `HTTP ${result.status}` : 'Failed'}
										</Text>
									</Flex>
									{result && !result.ok && <Text as="p" size="1" color="red">{result.error}</Text>}
								</div>
							);
						})}
					</Grid>
				</Card>
			)}
			<Text as="p" size="1" color="gray" mt="4">
				Hosts are checked through their status agents. An application is reachable when its HTTPS URL answers
				through the active proxy (redirects and sign-in prompts count); that does not prove it is healthy.
			</Text>
		</Box>
	);
}

function serviceHref({ href, service, path = '' }) {
	return href ?? `${window.location.protocol}//${service}.${window.location.hostname}${path}`;
}

const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');

function usePrefersDark() {
	return useSyncExternalStore(
		(onChange) => {
			darkQuery.addEventListener('change', onChange);
			return () => darkQuery.removeEventListener('change', onChange);
		},
		() => darkQuery.matches,
	);
}

function ServiceIcon({ icon, title }) {
	return <img src={icon} alt="" width="24" height="24" style={{ display: 'block' }} />;
}

const DOT_COLORS = { ok: 'var(--green-9)', down: 'var(--red-9)', unknown: 'var(--gray-8)' };

function StatusDot({ state, label }) {
	return (
		<span
			role="img"
			aria-label={label}
			title={label}
			style={{ display: 'block', flex: 'none', width: 8, height: 8, borderRadius: '50%', background: DOT_COLORS[state] }}
		/>
	);
}

function DnsStrip({ status }) {
	const summary = dnsSummary(status);
	return (
		<Flex justify="center" align="center" gap="3" wrap="wrap" mb="5" aria-label="DNS status">
			<Text size="1" color="gray" style={{ textTransform: 'uppercase', letterSpacing: '0.08em' }}>DNS</Text>
			{summary ? (
				summary.resolvers.map(({ name, state, detail }) => (
					<Flex key={name} align="center" gap="1">
						<StatusDot state={state} label={`${name} Pi-hole: ${detail}`} />
						<Text size="1" color={state === 'down' ? 'red' : 'gray'}>{name}</Text>
					</Flex>
				))
			) : (
				<Text size="1" color="gray">Checking</Text>
			)}
			{summary?.proxy === 'standby' && <Badge color="amber" size="1">Standby proxy active</Badge>}
		</Flex>
	);
}

function ServiceCard({ item, summary, hasProblems, applicationStatus }) {
	const dot = serviceDot(applicationStatus, item.service);
	return (
		<Card asChild size="2">
			<a href={serviceHref(item)} style={{ textDecoration: 'none', display: 'flex', alignItems: 'center' }}>
				<Flex align="center" justify="between" gap="3" style={{ flex: 1 }}>
					<Flex align="center" gap="3">
						<ServiceIcon icon={item.icon} title={item.title} />
						<Flex direction="column" gap="1">
							<Text size="3" weight="medium">{item.title}</Text>
							{item.status && <Text size="2" color={hasProblems ? 'red' : 'gray'}>{summary}</Text>}
						</Flex>
					</Flex>
					{dot && <StatusDot {...dot} />}
				</Flex>
			</a>
		</Card>
	);
}

function CommandPalette({ open, onOpenChange }) {
	const [query, setQuery] = useState('');
	const [selected, setSelected] = useState(0);

	const matches = useMemo(() => {
		const q = query.trim().toLowerCase();
		return SERVICES.filter(({ title }) => title.toLowerCase().includes(q));
	}, [query]);

	// Reset the query whenever the palette closes
	function handleOpenChange(nextOpen) {
		if (!nextOpen) {
			setQuery('');
			setSelected(0);
		}
		onOpenChange(nextOpen);
	}

	function handleSearchKeyDown(event) {
		if (matches.length === 0) {
			return;
		}
		const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
		if (step) {
			event.preventDefault();
			const next = (selected + step + matches.length) % matches.length;
			setSelected(next);
			document.getElementById(`palette-option-${next}`)?.scrollIntoView({ block: 'nearest' });
		} else if (event.key === 'Enter') {
			event.preventDefault();
			window.location.assign(serviceHref(matches[selected]));
		}
	}

	return (
		<Dialog.Root open={open} onOpenChange={handleOpenChange}>
			<Dialog.Content size="2" maxWidth="32rem" aria-describedby={undefined}>
				<Dialog.Title size="4">Find a service</Dialog.Title>
				<TextField.Root
					placeholder="Search services..."
					autoFocus
					value={query}
					onChange={(event) => {
						setQuery(event.target.value);
						setSelected(0);
					}}
					onKeyDown={handleSearchKeyDown}
					aria-label="Search services"
					role="combobox"
					aria-expanded={matches.length > 0}
					aria-controls="palette-options"
					aria-activedescendant={matches.length > 0 ? `palette-option-${selected}` : undefined}
				/>
				<Flex id="palette-options" role="listbox" direction="column" gap="1" mt="3" style={{ maxHeight: '18rem', overflowY: 'auto' }}>
					{matches.map((item, index) => (
						<Link
							key={item.title}
							id={`palette-option-${index}`}
							role="option"
							aria-selected={index === selected}
							onMouseMove={() => setSelected(index)}
							href={serviceHref(item)}
							size="3"
							color="gray"
							highContrast
							style={{ padding: 'var(--space-2) var(--space-3)', borderRadius: 'var(--radius-3)', background: index === selected ? 'var(--accent-a4)' : undefined }}
						>
							{item.title}
						</Link>
					))}
					{matches.length === 0 && (
						<Text size="2" color="gray">No services match your search.</Text>
					)}
				</Flex>
				<VisuallyHidden>
					<Text role="status" aria-live="polite">
						{matches.length === 0 ? 'No services match your search.' : ''}
					</Text>
				</VisuallyHidden>
				<Text as="p" size="1" color="gray" mt="3">
					Press <Kbd>Enter</Kbd> to open. Press <Kbd>Esc</Kbd> to close.
				</Text>
			</Dialog.Content>
		</Dialog.Root>
	);
}

export default function App() {
	const prefersDark = usePrefersDark();
	const [paletteOpen, setPaletteOpen] = useState(false);
	const isStatusPage = window.location.pathname === '/live-status';
	const status = useHostStatus();
	const applicationStatus = useApplicationStatus();
	const summary = statusSummary(status, applicationStatus, STATUS_SERVICES);
	const hasProblems = problemCount(status, applicationStatus, STATUS_SERVICES).problems > 0;

	useEffect(() => {
		function handleKeyDown(event) {
			if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
				event.preventDefault();
				setPaletteOpen(true);
			}
		}
		document.addEventListener('keydown', handleKeyDown);
		return () => document.removeEventListener('keydown', handleKeyDown);
	}, []);

	return (
		<Theme
			appearance={prefersDark ? 'dark' : 'light'}
			accentColor="blue"
			grayColor="slate"
			radius="medium"
		>
			<Box minHeight="100dvh" py={isStatusPage ? '4' : '7'} px="4" style={{ background: 'var(--gray-2)' }}>
				<Container size="4" maxWidth={isStatusPage ? '100rem' : undefined}>
					<Heading as="h1" size={isStatusPage ? '6' : '8'} align="center" mb={isStatusPage ? '1' : '3'}>CENTCOM</Heading>
					<DnsStrip status={status} />
					{isStatusPage ? (
						<OperationalStatus status={status} applicationStatus={applicationStatus} />
					) : (
						<>
							{SECTIONS.map(({ title, items }, index) => (
								<Fragment key={title}>
									{index > 0 && <Separator size="4" my="5" style={{ width: '100%' }} />}
									<Heading as="h2" size="1" color="gray" mb="3" style={{ textTransform: 'uppercase', letterSpacing: '0.08em' }}>{title}</Heading>
									<Grid className="service-grid" columns={{ initial: '1', sm: '2', md: '3' }} gap="3">
										{items.map((item) => (
											<ServiceCard key={item.title} item={item} summary={summary} hasProblems={hasProblems} applicationStatus={applicationStatus} />
										))}
									</Grid>
								</Fragment>
							))}
						</>
					)}
					<Flex className="search-hint" justify="center" mt="6">
						<Text size="2" color="gray">
							Press <Kbd>⌘K</Kbd> to search services
						</Text>
					</Flex>
				</Container>
			</Box>
			<CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} />
		</Theme>
	);
}
