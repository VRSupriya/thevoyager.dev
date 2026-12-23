// Site-wide settings. Import from anywhere with `import { ... } from '../consts'`.

export const SITE_NAME = 'The Voyager';
export const SITE_TAGLINE = "Exploring the frontier, building what's next!";
export const SITE_TITLE = "The Voyager — Exploring the frontier, building what's next";
export const SITE_DESCRIPTION =
	"An AI architect's journey through LLM systems, agents, cloud and data architecture: daily briefs, deep dives, builds and research toward new LLM architectures.";

// Dates on the Today page ("today", "this week") are worked out in this time zone.
export const TIME_ZONE = 'Asia/Dubai';

export const SUBSTACK_URL = 'https://voyager2050.substack.com';
export const SUBSTACK_EMBED = 'https://voyager2050.substack.com/embed';

export const LINKS = {
	github: 'https://github.com/VRSupriya',
	substack: SUBSTACK_URL,
	linkedin: 'https://www.linkedin.com/in/vsupriya',
};

// Public contact address shown on the Contact page (AdSense reviewers look for one). Leave empty to show links only.
export const CONTACT_EMAIL = 'exp@thevoyager.dev';

// AdSense publisher id, e.g. "ca-pub-1234567890123456". Set PUBLIC_ADSENSE_CLIENT in the Cloudflare Pages build
// settings once Google gives you the id. While it is empty no Google script is loaded at all.
export const ADSENSE_CLIENT: string = import.meta.env.PUBLIC_ADSENSE_CLIENT ?? '';

export const NAV = [
	{ href: '/', label: 'Today' },
	{ href: '/brief/', label: 'Brief' },
	{ href: '/deep-dives/', label: 'Deep Dives', short: 'Dives' },
	{ href: '/papers/', label: 'Papers' },
	// On phones these move under "More" (G2).
	{ href: '/writing/', label: 'Writing', more: true },
	{ href: '/projects/', label: 'Projects', more: true },
	{ href: '/about/', label: 'About', more: true },
] as { href: string; label: string; short?: string; more?: boolean }[];

// Deep Dives tracks, in tab order. `day` is the weekday the track runs (0 = Sunday).
export const TRACKS = [
	{ slug: 'models-agentic', emoji: '🚀', label: 'Models & Agentic', day: 1 },
	{ slug: 'research', emoji: '🔬', label: 'Research', day: 2 },
	{ slug: 'system', emoji: '🏗️', label: 'System', day: 3 },
	{ slug: 'interview', emoji: '🎯', label: 'Interview', day: 4 },
	{ slug: 'github', emoji: '💻', label: 'GitHub', day: 5 },
	{ slug: 'build', emoji: '🛠️', label: 'Builds', day: 6 },
	{ slug: 'lab', emoji: '🧪', label: 'Lab', day: 0 },
	{ slug: 'recap', emoji: '🔁', label: 'Recap', day: null },
	{ slug: 'radar', emoji: '🎓', label: 'Learning Radar', day: null },
] as const;

export type TrackSlug = (typeof TRACKS)[number]['slug'];
export const TRACK_SLUGS = TRACKS.map((t) => t.slug) as [TrackSlug, ...TrackSlug[]];

export function getTrack(slug: string) {
	return TRACKS.find((t) => t.slug === slug)!;
}
