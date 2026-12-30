/**
 * AHH handoff plugin for DeepSeek Harness (Cordis).
 *
 * Scope, deliberately narrow:
 *  - reads occupancy from the harness' own `ctx.tokenMeter` (never re-implements
 *    token counting, never touches the built-in compaction backend);
 *  - injects at most one reminder per tier as a plugin-authored notice message;
 *  - injects one resume pointer at the start of a session that finds a handoff;
 *  - writes nothing outside `<cwd>/.handoff`;
 *  - every failure is contained: a broken AHH must never break a turn.
 *
 * Mount (isolated test profile only until the user authorizes otherwise):
 *   dsh plugin --profile <test-profile> add <this directory>
 */

import { createHash } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { createUserMessage } from '@deepseek-ai/dsh-llm';

import { DEFAULT_CONFIG, decide, evaluatePressure, orderTaskEntries, parseMeta, resumeNotice } from './decide.mjs';

export const name = 'ahh-handoff';
// No inject declaration on purpose: a missing token meter must degrade this
// plugin to "no measurement", not keep it pending or fail the whole runtime.
// Cordis `inject` lists are hard dependencies, so the meter is looked up
// opportunistically through `ctx.get()` in `pressureSnapshot`.

// Message provenance: the source `kind` must be the registered producer name
// (our plugin's exported `name`), never a generic "plugin" label — the session
// format rejects unknown producers.
const PLUGIN_SOURCE = { kind: 'ahh-handoff' };

function stateDir(cwd) {
	return join(cwd, '.handoff', '.state');
}

function stateFile(cwd, sessionId) {
	const digest = createHash('sha256').update(String(sessionId || 'default')).digest('hex').slice(0, 16);
	return join(stateDir(cwd), `dsh-${digest}.json`);
}

function readState(path) {
	try {
		return JSON.parse(readFileSync(path, 'utf8'));
	} catch {
		return {};
	}
}

function writeState(path, state) {
	try {
		mkdirSync(join(path, '..'), { recursive: true });
		writeFileSync(path, JSON.stringify(state), 'utf8');
	} catch {
		/* state is an optimisation, never a requirement */
	}
}

function trace(logPath, entry) {
	if (!logPath) return;
	try {
		appendFileSync(logPath, JSON.stringify({ at: new Date().toISOString(), ...entry }) + '\n', 'utf8');
	} catch {
		/* tracing is diagnostic only */
	}
}

/** Handoff tasks in the session dir, each with its file shape for ordering. */
function handoffEntries(cwd) {
	try {
		const root = join(cwd, '.handoff');
		if (!existsSync(root)) return [];
		return readdirSync(root, { withFileTypes: true })
			.filter((entry) => entry.isDirectory() && !entry.name.startsWith('.'))
			.map((entry) => {
				const file = join(root, entry.name, 'CURRENT.md');
				if (!existsSync(file)) return null;
				let mtime = 0;
				let meta = null;
				try {
					mtime = statSync(file).mtimeMs;
				} catch {
					mtime = 0;
				}
				try {
					meta = parseMeta(readFileSync(file, 'utf8'));
				} catch {
					meta = null;
				}
				const revision = Number.isInteger(meta?.revision) ? meta.revision : 0;
				return { name: entry.name, mtime, revision, meta };
			})
			.filter(Boolean);
	} catch {
		return [];
	}
}

function meterOf(ctx) {
	try {
		return ctx?.get?.('tokenMeter') ?? ctx?.tokenMeter ?? null;
	} catch {
		return null;
	}
}

/**
 * The session's directory. `session.cwd` is not populated during the very first
 * pre-step of a fresh session, so fall back to the sandbox policy's workspace
 * root — the same fallback native plugins use.
 */
function workspaceRootOf(ctx, session) {
	try {
		const policy = ctx?.get?.('sandboxPolicy') ?? ctx?.sandboxPolicy ?? null;
		const resolved = typeof policy?.resolve === 'function' ? policy.resolve({ session }) : policy;
		const root = resolved?.workspaceRoot;
		return typeof root === 'string' && root.length > 0 ? root : null;
	} catch {
		return null;
	}
}

function pressureSnapshot(ctx, agent) {
	try {
		const session = agent?.session;
		const meter = meterOf(ctx);
		if (!meter || !session) return null;
		if (typeof meter.contextPressure === 'function') {
			return meter.contextPressure(session) || null;
		}
		if (typeof meter.measure === 'function') {
			const measured = meter.measure(session) || {};
			return { pressureTokens: measured.totalTokens, contextWindow: undefined };
		}
	} catch {
		return null;
	}
	return null;
}

function noticeMessage(text) {
	return createUserMessage({
		content: [{ type: 'text', text }],
		source: { ...PLUGIN_SOURCE, form: 'notice', summary: 'context handoff' },
	});
}

export function apply(ctx, config = {}) {
	const merged = { ...DEFAULT_CONFIG, ...config, thresholds: { ...DEFAULT_CONFIG.thresholds, ...(config.thresholds || {}) }, latch: { ...DEFAULT_CONFIG.latch, ...(config.latch || {}) } };
	const resumeSeen = new Set();
	trace(merged.debugLog, { phase: 'apply', config: Object.keys(config), thresholds: merged.thresholds });

	ctx.on('agent/pre-step', async (payload, next) => {
		trace(merged.debugLog, { phase: 'pre-step:enter', hasAgent: Boolean(payload?.agent) });
		const decision = await next();
		if (decision.kind === 'reject') return decision;
		const agent = payload?.agent;
		const session = agent?.session;
		const cwd = session?.cwd ?? workspaceRootOf(ctx, session);
		trace(merged.debugLog, { phase: 'pre-step:session', sessionId: session?.id ?? null, cwd: cwd ?? null });
		if (!cwd) return decision;
		const sessionId = agent?.session?.id || 'default';
		const messages = [];

		try {
			if (!resumeSeen.has(sessionId)) {
				resumeSeen.add(sessionId);
				const entries = handoffEntries(cwd);
				const tasks = orderTaskEntries(entries);
				const selected = entries.find((entry) => entry.name === tasks[0]) || null;
				const text = tasks.length > 0 ? resumeNotice(tasks, `.handoff/${tasks[0]}/CURRENT.md`, selected?.meta ?? null) : '';
				trace(merged.debugLog, {
					phase: 'resume',
					sessionId,
					tasks,
					selected: tasks[0] ?? null,
					status: selected?.meta?.status ?? null,
					revision: selected?.meta?.revision ?? null,
					generatedBy: selected?.meta?.generated_by ?? null,
					notified: Boolean(text),
				});
				if (text) messages.push(noticeMessage(text));
			}
		} catch {
			/* ignore */
		}

		try {
			const snapshot = pressureSnapshot(ctx, agent);
			if (snapshot) {
				const evaluated = evaluatePressure(snapshot, merged);
				const file = stateFile(cwd, sessionId);
				const result = decide(evaluated, readState(file), merged);
				// The state file doubles as the acceptance log: one row per evaluated
				// step, so a lab run can be inspected without touching stdout.
				writeState(file, {
					...result.state,
					tier: evaluated.tierName,
					percent: evaluated.percent,
					source: evaluated.source,
					tokens: evaluated.tokens ?? null,
					window: evaluated.window ?? null,
					updatedAt: new Date().toISOString(),
				});
				trace(merged.debugLog, {
					phase: 'pressure',
					sessionId,
					meter: 'present',
					snapshot,
					tier: evaluated.tierName,
					percent: evaluated.percent,
					source: evaluated.source,
					notified: Boolean(result.notify && result.notice),
				});
				if (result.notify && result.notice) messages.push(noticeMessage(result.notice));
			} else {
				trace(merged.debugLog, { phase: 'pressure', sessionId, meter: meterOf(ctx) ? 'present' : 'absent', snapshot: null });
			}
		} catch (error) {
			trace(merged.debugLog, { phase: 'pressure', sessionId, error: String((error && error.message) || error) });
			/* never break a turn because monitoring failed */
		}

		if (messages.length === 0) return decision;
		return { kind: 'enter', messages: [...decision.messages, ...messages] };
	});

	ctx.on('session/event', (session, event) => {
		try {
			if (event?.type !== 'compaction/end') return;
			const cwd = session?.cwd;
			if (!cwd) return;
			writeState(stateFile(cwd, session?.id), { armed: 0, reason: 'compaction' });
			trace(merged.debugLog, { phase: 'compaction/end', sessionId: session?.id ?? null });
		} catch {
			/* ignore */
		}
	});
}
