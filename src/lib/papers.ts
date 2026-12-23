// Paper Room data: ranked topic lists (src/data/papers/*.json, written by scripts/fetch_papers.py),
// guides (the `papers` collection), the shared glossary and the Markdown renderer for guide text.
import { createMarkdownProcessor } from '@astrojs/markdown-remark';
import { getCollection, type CollectionEntry } from 'astro:content';
import rehypeKatex from 'rehype-katex';
import remarkMath from 'remark-math';
import fs from 'node:fs';
import path from 'node:path';
import { parse } from 'yaml';

export interface ListedPaper {
	id: string;
	arxiv?: string;
	version?: number;
	doi?: string;
	title: string;
	authors?: string[];
	year?: number;
	date?: string;
	venue?: string;
	abstract?: string;
	tldr?: string;
	citations?: number;
	influential?: number;
	cites_per_year?: number;
	upvotes?: number;
	code?: string;
	is_survey?: boolean;
	readable_here?: boolean;
	oa_url?: string;
	noticed?: boolean;
	signals: Record<'relevance' | 'impact' | 'recency' | 'buzz' | 'learner', number>;
	scores: Partial<Record<ListKind, number>>;
	sources: string[];
}
export type ListKind = 'start_here' | 'influential' | 'trending';

export interface TopicData {
	slug: string;
	title: string;
	blurb: string;
	query: string;
	generated: string;
	candidates: number;
	classic: string | null;
	reading_path: { why: string; id: string }[];
	lists: Record<ListKind, string[]>;
	papers: Record<string, ListedPaper>;
	weights: Record<ListKind, Record<string, number>>;
}

export const LIST_TABS: { kind: ListKind; label: string; hint: string }[] = [
	{ kind: 'start_here', label: 'Start here', hint: 'Surveys, classics and papers that are easy to read here, for a first visit to the topic.' },
	{ kind: 'influential', label: 'Most influential', hint: 'The papers the field keeps citing, adjusted for age so newer work is not buried.' },
	{ kind: 'trending', label: 'New', hint: 'From the last 18 months. Papers people have already noticed come first; the newest are too fresh to judge.' },
];

const files = import.meta.glob<TopicData>('../data/papers/*.json', { eager: true, import: 'default' });

/** Topics in the order of config/paper-topics.yml, only those that have ranked data. */
export function getTopics(): TopicData[] {
	const bySlug = new Map(Object.entries(files).map(([path, data]) => [path.split('/').pop()!.replace('.json', ''), data]));
	const config = parse(fs.readFileSync(path.join(process.cwd(), 'config/paper-topics.yml'), 'utf8')) as { topics: { slug: string }[] };
	return config.topics
		.map((t) => bySlug.get(t.slug))
		.filter((t): t is TopicData => Boolean(t?.lists));
}

export type Guide = CollectionEntry<'papers'>;

export async function getGuides(): Promise<Map<string, Guide>> {
	const all = await getCollection('papers');
	return new Map(all.map((g) => [g.data.arxiv, g]));
}

export const readerUrl = (arxiv: string) => `/papers/read/${arxiv}/`;
export const topicUrl = (slug: string) => `/papers/${slug}/`;
export const arxivHtml = (arxiv: string, version?: number) => `https://arxiv.org/html/${arxiv}${version ? `v${version}` : ''}`;
export const arxivPdf = (arxiv: string, version?: number) => `https://arxiv.org/pdf/${arxiv}${version ? `v${version}` : ''}`;
export const arxivAbs = (arxiv: string) => `https://arxiv.org/abs/${arxiv}`;

/** Where a paper without an arXiv id can be read. */
export function externalUrl(p: ListedPaper): string | undefined {
	if (p.arxiv) return arxivAbs(p.arxiv);
	if (p.oa_url) return p.oa_url;
	if (p.doi) return `https://doi.org/${p.doi}`;
	return undefined;
}

export function authorLine(authors: string[] = []): string {
	const named = authors.filter((a) => a !== 'et al.');
	if (!named.length) return '';
	const more = authors.includes('et al.') ? ' et al.' : '';
	if (named.length === 1) return named[0] + more;
	if (more) return `${named[0]}${more}`.replace(/ et al\.$/, '') + ' et al.';
	return named.length === 2 ? named.join(' and ') : `${named.slice(0, -1).join(', ')} and ${named.at(-1)}`;
}

// ── glossary and Markdown ──────────────────────────────────────────────────

export type Glossary = Map<string, { term: string; short: string }>;

export async function getGlossary(): Promise<Glossary> {
	const all = await getCollection('glossary');
	return new Map(all.map((e) => [e.id, e.data]));
}

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

let processor: Awaited<ReturnType<typeof createMarkdownProcessor>> | undefined;

/**
 * Renders guide Markdown: $math$ with KaTeX, [[term]] as a glossary tooltip and [text](paper:S3) as a link
 * that opens that spot of the paper in the reader (and on arXiv when scripts are off).
 */
export async function renderMd(text: string | undefined, ctx: { arxiv: string; version: number; glossary: Glossary }, inline = false) {
	if (!text) return '';
	processor ??= await createMarkdownProcessor({ remarkPlugins: [remarkMath], rehypePlugins: [rehypeKatex], syntaxHighlight: false });
	const withTerms = text.replace(/\[\[([a-z0-9-]+)(?:\|([^\]]+))?\]\]/g, (_, id: string, shown?: string) => {
		const g = ctx.glossary.get(id);
		const label = shown ?? g?.term ?? id;
		if (!g) return label;
		return `<span class="gl" tabindex="0" data-term="${id}">${esc(label)}<span class="gl-tip" role="tooltip"><b>${esc(g.term)}</b> ${esc(g.short)}</span></span>`;
	});
	let { code } = await processor.render(withTerms);
	const base = arxivHtml(ctx.arxiv, ctx.version);
	code = code.replace(/href="paper:([A-Za-z0-9.]+)"/g, (_, a: string) => `href="${base}#${a}" data-anchor="${a}" target="paper-frame"`);
	if (inline) code = code.replace(/^<p>([\s\S]*)<\/p>\s*$/, '$1');
	return code;
}

export async function renderLatex(latex: string) {
	return renderMd(`$$\n${latex}\n$$`, { arxiv: '', version: 0, glossary: new Map() });
}
