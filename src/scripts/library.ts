// Paper Room library: the papers a reader saves, with status, notes, takeaways and review dates.
// Kept in this browser only (localStorage); export and import move it between devices.

export type Status = 'to-read' | 'reading' | 'read';

export interface LibraryPaper {
	id: string;
	arxiv?: string;
	title: string;
	authors?: string;
	year?: number;
	url: string;
	topic?: string;
	status: Status;
	favourite?: boolean;
	/** Highest reading pass finished: 0 to 3. */
	pass: number;
	notes: string;
	takeaways: string[];
	tags: string[];
	quiz?: { right: number; total: number };
	added: string;
	updated: string;
	readAt?: string;
	/** Spaced review: next due date and how many reviews are done (3 days, 1 week, 1 month). */
	review?: { next: string; stage: number };
}

interface Store {
	version: 1;
	papers: Record<string, LibraryPaper>;
}

const KEY = 'voyager.paper-library.v1';
export const REVIEW_DAYS = [3, 7, 30];

const today = () => new Date().toISOString().slice(0, 10);
const addDays = (days: number) => new Date(Date.now() + days * 864e5).toISOString().slice(0, 10);

let memory: Store = { version: 1, papers: {} };

export function load(): Store {
	try {
		const raw = localStorage.getItem(KEY);
		if (raw) {
			const s = JSON.parse(raw) as Store;
			if (s && s.papers) memory = s;
		}
	} catch {
		/* storage blocked: keep working in memory for this visit */
	}
	return memory;
}

function save(s: Store) {
	memory = s;
	try {
		localStorage.setItem(KEY, JSON.stringify(s));
	} catch {
		/* storage blocked or full */
	}
	document.dispatchEvent(new CustomEvent('library-change'));
}

export function get(id: string): LibraryPaper | undefined {
	return load().papers[id];
}

export function all(): LibraryPaper[] {
	return Object.values(load().papers).sort((a, b) => b.updated.localeCompare(a.updated));
}

/** Adds the paper if it is new, then applies the changes. */
export function upsert(base: Partial<LibraryPaper> & { id: string; title: string; url: string }, changes: Partial<LibraryPaper> = {}) {
	const s = load();
	const now = today();
	const current: LibraryPaper = s.papers[base.id] ?? {
		status: 'to-read',
		pass: 0,
		notes: '',
		takeaways: ['', '', ''],
		tags: [],
		added: now,
		...base,
		updated: now,
	};
	const next: LibraryPaper = { ...current, ...changes, updated: now };
	if (changes.status === 'read' && current.status !== 'read') {
		next.readAt = now;
		next.review = { next: addDays(REVIEW_DAYS[0]), stage: 0 };
	}
	if (changes.pass !== undefined) next.pass = Math.max(current.pass, changes.pass);
	if (next.pass >= 1 && next.status === 'to-read') next.status = 'reading';
	s.papers[base.id] = next;
	save(s);
	return next;
}

export function remove(id: string) {
	const s = load();
	delete s.papers[id];
	save(s);
}

export function markReviewed(id: string) {
	const p = get(id);
	if (!p) return;
	const stage = (p.review?.stage ?? 0) + 1;
	upsert(p, { review: stage < REVIEW_DAYS.length ? { next: addDays(REVIEW_DAYS[stage]), stage } : undefined });
}

export function dueForReview(): LibraryPaper[] {
	const t = today();
	return all().filter((p) => p.review && p.review.next <= t);
}

// ── export and import ──────────────────────────────────────────────────────

function download(name: string, text: string, type: string) {
	const url = URL.createObjectURL(new Blob([text], { type }));
	const a = document.createElement('a');
	a.href = url;
	a.download = name;
	document.body.append(a);
	a.click();
	a.remove();
	setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function exportJson() {
	download(`paper-library-${today()}.json`, JSON.stringify(load(), null, 1), 'application/json');
}

const bibEsc = (s = '') => s.replace(/[{}\\]/g, '');

export function exportBibtex() {
	const entries = all().map((p) => {
		const first = (p.authors ?? '').replace(/ et al\.$/, '').split(/, | and /)[0].trim();
		const surname = first.split(' ').pop()?.toLowerCase().normalize('NFKD').replace(/[^a-z]/g, '') || 'paper';
		const key = `${surname}${p.year ?? ''}${p.arxiv ? `_${p.arxiv.replace('.', '')}` : ''}`;
		const fields = [
			`  title = {${bibEsc(p.title)}}`,
			p.authors && `  author = {${bibEsc(p.authors.replace(/, /g, ' and ').replace(/ and et al\.$| et al\.$/, ' and others'))}}`,
			p.year && `  year = {${p.year}}`,
			p.arxiv && `  eprint = {${p.arxiv}}`,
			p.arxiv && '  archivePrefix = {arXiv}',
			`  url = {${p.url}}`,
		].filter(Boolean);
		return `@misc{${key},\n${fields.join(',\n')}\n}`;
	});
	download(`paper-library-${today()}.bib`, entries.join('\n\n') + '\n', 'application/x-bibtex');
}

export function exportMarkdown() {
	const lines = ['# My paper library', ''];
	for (const p of all()) {
		lines.push(`## ${p.title}${p.year ? ` (${p.year})` : ''}`, '');
		lines.push(`${p.authors ?? ''}  `, `${p.url}  `, `Status: ${p.status}${p.pass ? ` · pass ${p.pass} of 3` : ''}${p.tags.length ? ` · tags: ${p.tags.join(', ')}` : ''}`, '');
		const t = p.takeaways.filter(Boolean);
		if (t.length) lines.push('**My takeaways**', '', ...t.map((x) => `- ${x}`), '');
		if (p.notes.trim()) lines.push('**Notes**', '', p.notes.trim(), '');
	}
	download(`paper-library-${today()}.md`, lines.join('\n'), 'text/markdown');
}

/** Merges a library file into this one; for the same paper the most recently updated copy wins. */
export async function importJson(file: File): Promise<number> {
	const data = JSON.parse(await file.text()) as Store;
	if (!data?.papers || typeof data.papers !== 'object') throw new Error('This is not a paper library file.');
	const s = load();
	let n = 0;
	for (const [id, p] of Object.entries(data.papers)) {
		if (!p?.title || !p.url) continue;
		if (!s.papers[id] || s.papers[id].updated <= p.updated) {
			s.papers[id] = { takeaways: ['', '', ''], tags: [], notes: '', pass: 0, status: 'to-read', ...p };
			n++;
		}
	}
	save(s);
	return n;
}

// ── "Save to library" buttons ──────────────────────────────────────────────

/** Buttons with data-paper='{"id":…,"title":…,"url":…}' toggle the paper in the library. */
export function wireSaveButtons(root: ParentNode = document) {
	const buttons = [...root.querySelectorAll<HTMLButtonElement>('button[data-paper]')];
	const paint = () => {
		for (const b of buttons) {
			const data = JSON.parse(b.dataset.paper!);
			const saved = Boolean(get(data.id));
			b.setAttribute('aria-pressed', String(saved));
			b.textContent = saved ? 'Saved ✓' : 'Save';
			b.title = saved ? 'Remove from your library' : 'Save to your library';
		}
	};
	for (const b of buttons) {
		b.hidden = false;
		b.addEventListener('click', () => {
			const data = JSON.parse(b.dataset.paper!);
			const saved = get(data.id);
			if (saved) {
				const hasWork = saved.notes.trim() || saved.takeaways.some(Boolean) || saved.pass > 0;
				if (!hasWork || confirm(`Remove "${saved.title}" and your notes on it from your library?`)) remove(data.id);
			}
			else upsert(data);
		});
	}
	document.addEventListener('library-change', paint);
	paint();
}
