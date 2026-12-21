import { defineCollection } from 'astro:content';
import { file, glob } from 'astro/loaders';
import { z } from 'astro/zod';
import { TRACK_SLUGS } from './consts';

// Fields shared by the two AI-curated collections (written by the routines).
const curated = {
	title: z.string(),
	date: z.coerce.date(),
	summary: z.string(),
	telegram: z.string().optional(),
	// Text people copy when they share the post: title, hook, points and hashtags. The site adds the link.
	share: z.string().optional(),
	// Older name for `share`; still accepted.
	linkedin: z.string().optional(),
	tags: z.array(z.string()).default([]),
	curated_with_ai: z.boolean().default(false),
	// Ids of related Deep Dives, e.g. "system/2026-10-14" (C8). Shown as "Go deeper" / "Related".
	related: z.array(z.string()).default([]),
	// Fixes made after publishing. Shown on the post and listed on /corrections/.
	corrections: z.array(z.object({ date: z.coerce.date(), text: z.string() })).default([]),
};

// ☕ AI Daily Brief: src/content/brief/YYYY-MM-DD.md
const brief = defineCollection({
	loader: glob({ base: './src/content/brief', pattern: '**/*.{md,mdx}' }),
	schema: z.object({
		...curated,
		// For the author only: sent privately on Telegram, never shown on the site.
		telegram_private: z.string().optional(),
	}),
});

// 🔭 Deep Dives: src/content/dives/<track>/YYYY-MM-DD.md
const dives = defineCollection({
	loader: glob({ base: './src/content/dives', pattern: '**/*.{md,mdx}' }),
	schema: z.object({
		...curated,
		track: z.enum(TRACK_SLUGS),
		week: z.number().int(),
		phase: z.string(),
		time_minutes: z.number().int(),
		read_minutes: z.number().int().optional(),
		// Three short points shown under the title and on the home card (C5).
		takeaways: z.array(z.string()).default([]),
		// A series the post belongs to, e.g. "Lab · Step 1", and its part number (P3).
		series: z.string().optional(),
		part: z.number().int().optional(),
		// For the author only: sent privately on Telegram, never shown on the site.
		telegram_private: z.string().optional(),
	}),
});

// ✍️ Your own posts. `draft: true` posts show in `npm run dev` but are never published.
const writing = defineCollection({
	loader: glob({ base: './src/content/writing', pattern: '**/*.{md,mdx}' }),
	schema: z.object({
		title: z.string(),
		date: z.coerce.date(),
		summary: z.string(),
		tags: z.array(z.string()).default([]),
		draft: z.boolean().default(false),
	}),
});

// Finished builds.
const projects = defineCollection({
	loader: glob({ base: './src/content/projects', pattern: '**/*.{md,mdx}' }),
	schema: z.object({
		title: z.string(),
		date: z.coerce.date(),
		summary: z.string(),
		repo: z.string().url().optional(),
		tags: z.array(z.string()).default([]),
	}),
});

// 📄 Paper Room guides: src/content/papers/<arxiv id>.yaml, one learning guide per paper.
// Written from the paper's full text (config/papers-playbook.md) and checked by scripts/check_paper_guide.py.
// Text fields are Markdown with $math$, [[glossary term]] and paper links like [Section 3](paper:S3).
const md = z.string();
const papers = defineCollection({
	loader: glob({ base: './src/content/papers', pattern: '*.yaml' }),
	schema: z.object({
		arxiv: z.string().regex(/^\d{4}\.\d{4,5}$/),
		// The arXiv version the guide was checked against; the reader opens this version.
		arxiv_version: z.number().int().min(1),
		title: z.string(),
		authors: z.array(z.string()).min(1),
		year: z.number().int(),
		venue: z.string().optional(),
		topics: z.array(z.string()).min(1),
		code: z.string().url().optional(),
		checked: z.coerce.date(),
		read_minutes: z.number().int(),
		// 1 = gentle, 2 = moderate, 3 = heavy going
		difficulty: z.number().int().min(1).max(3),
		tldr: md,
		glance: z.object({ problem: md, idea: md, result: md, why_it_matters: md }),
		prerequisites: z.array(z.object({ term: z.string(), explain: md })).default([]),
		key_ideas: z.array(z.object({ title: z.string(), simple: md, practitioner: md, expert: md })).min(1),
		diagram: z.string().optional(),
		diagram_caption: z.string().optional(),
		pass1: z.object({ minutes: z.number().int(), goal: md, steps: z.array(md).min(1) }),
		sections: z.array(
			z.object({
				anchor: z.string(),
				title: z.string(),
				importance: z.enum(['core', 'useful', 'skim', 'skip']),
				get: md,
				explain: md.optional(),
			}),
		),
		figures: z.array(z.object({ label: z.string(), anchor: z.string(), how_to_read: md })).default([]),
		math: z
			.array(
				z.object({
					name: z.string(),
					anchor: z.string().optional(),
					latex: z.string(),
					reading: md,
					symbols: z.array(z.object({ symbol: z.string(), meaning: md })).default([]),
					example: md.optional(),
				}),
			)
			.default([]),
		pass3: z.object({
			claims: z.array(z.object({ claim: md, evidence: md, anchor: z.string().optional() })).default([]),
			limitations: z.array(md).default([]),
			reviewer_questions: z.array(md).default([]),
			try_it: z.array(md).default([]),
		}),
		quiz: z.array(z.object({ q: md, a: md })).min(3),
		read_next: z.array(z.object({ arxiv: z.string().optional(), title: z.string(), why: md })).default([]),
		// Numbers the guide quotes, each checked against the paper's text by check_paper_guide.py --online.
		numbers: z.array(z.object({ value: z.string(), where: z.string(), means: z.string() })).default([]),
		curated_with_ai: z.boolean().default(true),
		corrections: z.array(z.object({ date: z.coerce.date(), text: z.string() })).default([]),
	}),
});

// Shared glossary for Paper Room: src/content/glossary.yaml, `term-id: { term, short }`.
const glossary = defineCollection({
	loader: file('./src/content/glossary.yaml'),
	schema: z.object({ term: z.string(), short: z.string() }),
});

export const collections = { brief, dives, writing, projects, papers, glossary };
