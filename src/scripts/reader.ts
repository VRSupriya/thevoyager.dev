// The Paper Room reader's behaviour: guide/paper switch, links into the paper, depth, library, passes, quiz
// and notes. Shared by the static reader (/papers/read/<id>/) and the search reader (/papers/open/).
import { get, upsert, wireSaveButtons } from './library';

export function initReader() {
	const reader = document.querySelector<HTMLElement>('.reader')!;
	const arxiv = reader.dataset.arxiv!;
	const frame = document.querySelector<HTMLIFrameElement>('iframe[name="paper-frame"]')!;
	const saveBtn = document.querySelector<HTMLButtonElement>('.save-btn')!;
	const base = JSON.parse(saveBtn.dataset.paper!);

	// Fit the reader under the sticky header.
	const header = document.querySelector<HTMLElement>('.site-header');
	const fit = () => reader.style.setProperty('--header-h', `${header?.offsetHeight ?? 0}px`);
	fit();
	addEventListener('resize', fit);

	// Phone: switch between guide and paper.
	const switches = [...document.querySelectorAll<HTMLButtonElement>('[data-show]')];
	const show = (which: string) => {
		reader.dataset.show = which;
		switches.forEach((b) => b.setAttribute('aria-selected', String(b.dataset.show === which)));
	};
	switches.forEach((b) => b.addEventListener('click', () => show(b.dataset.show!)));
	show('guide');

	// Links into the paper move the paper there instead of leaving the page.
	let format = 'html';
	document.addEventListener('click', (e) => {
		const a = (e.target as HTMLElement).closest<HTMLAnchorElement>('a[data-anchor]');
		if (!a) return;
		e.preventDefault();
		if (format !== 'html') setFormat('html');
		frame.src = `${frame.dataset.html}#${a.dataset.anchor}`;
		if (matchMedia('(max-width: 899px)').matches) show('paper');
	});
	const formatBtns = [...document.querySelectorAll<HTMLButtonElement>('[data-format]')];
	const setFormat = (f: string) => {
		format = f;
		frame.src = f === 'pdf' ? frame.dataset.pdf! : frame.dataset.html!;
		formatBtns.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.format === f)));
	};
	formatBtns.forEach((b) => b.addEventListener('click', () => setFormat(b.dataset.format!)));

	// Explanation depth, remembered across papers.
	const depthBtns = [...document.querySelectorAll<HTMLButtonElement>('[data-depth-btn]')];
	const setDepth = (d: string) => {
		reader.dataset.depth = d;
		depthBtns.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.depthBtn === d)));
		try {
			localStorage.setItem('voyager.paper-depth', d);
		} catch {}
	};
	depthBtns.forEach((b) => b.addEventListener('click', () => setDepth(b.dataset.depthBtn!)));
	try {
		const d = localStorage.getItem('voyager.paper-depth');
		if (d && ['simple', 'practitioner', 'expert'].includes(d)) setDepth(d);
	} catch {}

	// Library: save, status, passes, checklist, quiz and notes.
	wireSaveButtons();
	document.querySelector<HTMLElement>('.g-save')!.hidden = false;
	const notes = document.querySelector<HTMLElement>('#notes')!;
	notes.hidden = false;
	const statusSel = document.querySelector<HTMLSelectElement>('[data-status]')!;
	const statusWrap = statusSel.closest<HTMLElement>('.g-status')!;
	const passNav = [...document.querySelectorAll<HTMLAnchorElement>('.pass-nav [data-pass]')];
	const doneBtns = [...document.querySelectorAll<HTMLButtonElement>('[data-done]')];
	const stepKey = `voyager.paper-steps.${arxiv}`;
	let steps: Record<string, boolean> = {};
	try {
		steps = JSON.parse(localStorage.getItem(stepKey) ?? '{}');
	} catch {}

	const paint = () => {
		const p = get(arxiv);
		statusWrap.hidden = !p;
		if (p) statusSel.value = p.status;
		const pass = p?.pass ?? 0;
		passNav.forEach((a) => a.classList.toggle('done', Number(a.dataset.pass) <= pass));
		doneBtns.forEach((b) => {
			const n = Number(b.dataset.done);
			b.hidden = false;
			b.textContent = n <= pass ? `Pass ${n} done ✓` : `I've done pass ${n}`;
			b.classList.toggle('btn-quiet', n <= pass);
		});
	};
	statusSel.addEventListener('change', () => upsert(base, { status: statusSel.value as 'to-read' | 'reading' | 'read' }));
	doneBtns.forEach((b) =>
		b.addEventListener('click', () => {
			const n = Number(b.dataset.done);
			upsert(base, { pass: n, ...(n === 3 ? { status: 'read' as const } : {}) });
		}),
	);
	for (const box of document.querySelectorAll<HTMLInputElement>('input[data-step]')) {
		box.checked = Boolean(steps[box.dataset.step!]);
		box.addEventListener('change', () => {
			steps[box.dataset.step!] = box.checked;
			try {
				localStorage.setItem(stepKey, JSON.stringify(steps));
			} catch {}
		});
	}

	// Quiz self-marking.
	const marks: Record<string, number> = {};
	const score = document.querySelector<HTMLElement>('.qz-score');
	const questions = document.querySelectorAll('.g-quiz .qz').length;
	document.querySelectorAll<HTMLElement>('.qz-mark').forEach((m) => (m.hidden = false));
	document.querySelectorAll<HTMLButtonElement>('[data-mark]').forEach((b) =>
		b.addEventListener('click', () => {
			const q = b.closest<HTMLElement>('.qz')!.dataset.q!;
			marks[q] = Number(b.dataset.mark);
			b.parentElement!.querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
			const answered = Object.keys(marks).length;
			const right = Object.values(marks).reduce((a, v) => a + v, 0);
			if (score) score.textContent = `${right} of ${answered} so far${answered === questions ? '. Done! Saved to your library.' : '.'}`;
			if (answered === questions) upsert(base, { quiz: { right, total: questions } });
		}),
	);

	// Notes autosave.
	const takes = [...notes.querySelectorAll<HTMLInputElement>('[data-take]')];
	const notesBox = notes.querySelector<HTMLTextAreaElement>('[data-notes]')!;
	const tags = notes.querySelector<HTMLInputElement>('[data-tags]')!;
	const savedMsg = notes.querySelector<HTMLElement>('[data-saved]')!;
	const fill = () => {
		const p = get(arxiv);
		takes.forEach((t, i) => (t.value = p?.takeaways[i] ?? ''));
		notesBox.value = p?.notes ?? '';
		tags.value = (p?.tags ?? []).join(', ');
	};
	let timer: number | undefined;
	const saveNotes = () => {
		clearTimeout(timer);
		timer = window.setTimeout(() => {
			upsert(base, {
				takeaways: takes.map((t) => t.value.trim()),
				notes: notesBox.value,
				tags: tags.value.split(',').map((t) => t.trim()).filter(Boolean),
			});
			savedMsg.textContent = 'Saved to your library.';
		}, 600);
	};
	[...takes, notesBox, tags].forEach((el) => el.addEventListener('input', saveNotes));

	fill();
	paint();
	document.addEventListener('library-change', paint);
}
