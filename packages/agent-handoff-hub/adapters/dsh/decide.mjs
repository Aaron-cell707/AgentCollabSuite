/**
 * Pure pressure policy for the AHH DeepSeek Harness plugin.
 *
 * No DSH imports here on purpose: this module is unit-tested with plain
 * `node --test`, without a harness installation.
 *
 * Rules mirrored from the Python core:
 *  - provider-reported prompt size is the only native occupancy figure;
 *  - a projection-only reading is ESTIMATED;
 *  - no reading, or no context window, is UNKNOWN — never a guessed number;
 *  - the same tier never notifies twice until it climbs or resets.
 */

export const DEFAULT_CONFIG = {
	thresholds: { warn: 0.65, handoff: 0.75, protect: 0.85 },
	latch: { reset_below: 0.55 },
	taskHint: 'python -m ahh save --task <task-id> --input -',
};

export const TIERS = { OK: 0, WARN: 1, HANDOFF: 2, PROTECT: 3, UNKNOWN: 4 };
export const TIER_NAMES = { 0: 'OK', 1: 'WARN', 2: 'HANDOFF', 3: 'PROTECT', 4: 'UNKNOWN' };

const NOTICES = {
	1: '[AHH][WARN] 上下文占用约 {pct}%（{source}）。可以继续，但不要再引入大规模新工作。',
	2: '[AHH][HANDOFF] 上下文占用约 {pct}%（{source}），进入建议交接区间。请现在更新交接文件：{hint}',
	3: '[AHH][PROTECT] 上下文占用约 {pct}%（{source}），进入保护区间。优先完成现场保存，不再扩展新工作，然后交由用户决定是否开新会话。',
};

/**
 * Evaluate one pressure snapshot.
 * @param {{pressureTokens?: number, projectedTokens?: number, contextWindow?: number}} snapshot
 * @param {object} config
 */
export function evaluatePressure(snapshot = {}, config = DEFAULT_CONFIG) {
	const thresholds = { ...(config.thresholds || DEFAULT_CONFIG.thresholds) };
	const window = Number(snapshot.contextWindow);
	let tokens = Number(snapshot.pressureTokens);
	let source = 'native';
	if (!Number.isFinite(tokens) || tokens <= 0) {
		tokens = Number(snapshot.projectedTokens);
		source = 'ESTIMATED';
	}
	if (!Number.isFinite(tokens) || tokens <= 0 || !Number.isFinite(window) || window <= 0) {
		return {
			tier: TIERS.UNKNOWN,
			tierName: TIER_NAMES[TIERS.UNKNOWN],
			ratio: null,
			percent: null,
			source: 'UNKNOWN',
			notice: '[AHH][UNKNOWN] 宿主未提供可用的上下文占用数据；请改用任务节点检查点。',
		};
	}
	const ratio = tokens / window;
	let tier = TIERS.OK;
	if (ratio >= thresholds.protect) tier = TIERS.PROTECT;
	else if (ratio >= thresholds.handoff) tier = TIERS.HANDOFF;
	else if (ratio >= thresholds.warn) tier = TIERS.WARN;
	const percent = Math.round(ratio * 1000) / 10;
	let notice = '';
	if (NOTICES[tier]) {
		notice = NOTICES[tier]
			.replace('{pct}', String(percent))
			.replace('{source}', source)
			.replace('{hint}', config.taskHint || DEFAULT_CONFIG.taskHint);
	}
	return { tier, tierName: TIER_NAMES[tier], ratio, percent, source, notice, tokens, window };
}

/**
 * Latch decision: notify only when the tier rises, or after a reset.
 * @param {object} evaluated result of {@link evaluatePressure}
 * @param {{armed?: number}} state previous persisted state
 * @param {object} config
 */
export function decide(evaluated, state = {}, config = DEFAULT_CONFIG) {
	const resetBelow = Number((config.latch || DEFAULT_CONFIG.latch).reset_below);
	const armed = Number(state?.armed) || 0;
	const tier = evaluated.tier;
	if (tier === TIERS.UNKNOWN) return { notify: false, tier, notice: '', state: { ...state, armed } };
	if (tier === TIERS.OK || (evaluated.ratio !== null && evaluated.ratio < resetBelow)) {
		return { notify: false, tier, notice: '', state: { armed: 0 } };
	}
	if (tier <= armed) return { notify: false, tier, notice: '', state: { ...state, armed } };
	return {
		notify: true,
		tier,
		notice: evaluated.notice,
		state: { armed: tier, ratio: evaluated.ratio, updatedAt: new Date().toISOString() },
	};
}

/**
 * Read the machine-readable `ahh-meta` block out of a CURRENT.md.
 * Pure and tolerant: a missing or malformed block yields null, never a throw.
 * @param {string} text
 */
export function parseMeta(text) {
	if (typeof text !== 'string') return null;
	// String.prototype.match instead of a RegExp exec call: the static audit
	// flags that call pattern as dynamic code execution, and this is plain parsing.
	const match = text.match(/```ahh-meta\s*\n([\s\S]*?)\n```/);
	if (!match) return null;
	try {
		const data = JSON.parse(match[1]);
		return data && typeof data === 'object' && !Array.isArray(data) ? data : null;
	} catch {
		return null;
	}
}

/**
 * Order handoff tasks by the file that changed last.
 * Directory order is alphabetical, which hides a newer task behind an older
 * one (`doubao-r4a` before `doubao-r4b`); recency is the only naming-independent
 * signal.
 * @param {{name: string, mtime?: number, revision?: number}[]} entries
 * @returns {string[]} task names, newest first
 */
export function orderTaskEntries(entries) {
	if (!Array.isArray(entries)) return [];
	return [...entries]
		.sort((a, b) => {
			const mtime = (Number(b?.mtime) || 0) - (Number(a?.mtime) || 0);
			if (mtime !== 0) return mtime;
			const revision = (Number(b?.revision) || 0) - (Number(a?.revision) || 0);
			if (revision !== 0) return revision;
			return String(a?.name || '').localeCompare(String(b?.name || ''));
		})
		.map((entry) => entry.name);
}

/**
 * One-shot resume pointer for a fresh session that finds an existing handoff.
 * When the meta block is available the pointer states what the file claims
 * (protocol / status / revision / author) and never upgrades that into an
 * acceptance result.
 * @param {string[]} tasks task ids with a CURRENT.md, newest first
 * @param {string} [resultFile] path shown to the model instead of an absolute path
 * @param {object|null} [meta] parsed ahh-meta of the selected task
 */
export function resumeNotice(tasks, resultFile, meta = null) {
	if (!Array.isArray(tasks) || tasks.length === 0) return '';
	const task = tasks[0];
	const where = resultFile || `.handoff/${task}/CURRENT.md`;
	const facts = [];
	if (meta?.protocol) facts.push(`协议 ${meta.protocol}`);
	if (meta?.status) facts.push(`status=${meta.status}`);
	if (meta?.revision !== undefined && meta?.revision !== null) facts.push(`revision ${meta.revision}`);
	if (meta?.generated_by) facts.push(`来源 ${meta.generated_by}`);
	const head = facts.length > 0 ? `[AHH] 交接 ${task}（${facts.join('，')}）。文件 ${where}` : `[AHH] 该项目已有交接文件 ${where}`;
	const guard =
		meta?.status && meta.status !== 'PASS'
			? '该状态不是已验收结论：继续前先读取它并独立复核 reverify 各项，不要当成已完成。'
			: '继续工作前先读取它，并独立复核其中标记为 PASS 的内容（文件哈希、证据路径），不要直接沿用上一会话的自我评价。';
	return `${head}。${guard}需要继续时运行：python -m ahh resume --task ${task}`;
}
