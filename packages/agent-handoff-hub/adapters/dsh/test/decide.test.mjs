// Unit tests for the pure policy module. No harness installation required.
//   node --test adapters/dsh/test/
import assert from 'node:assert/strict';
import test from 'node:test';

import { DEFAULT_CONFIG, TIERS, decide, evaluatePressure, orderTaskEntries, parseMeta, resumeNotice } from '../decide.mjs';

const cfg = DEFAULT_CONFIG;

test('30% is silent', () => {
	const result = evaluatePressure({ pressureTokens: 30000, contextWindow: 100000 }, cfg);
	assert.equal(result.tier, TIERS.OK);
	assert.equal(result.percent, 30);
	assert.equal(result.notice, '');
});

test('65% enters WARN', () => {
	const result = evaluatePressure({ pressureTokens: 65000, contextWindow: 100000 }, cfg);
	assert.equal(result.tier, TIERS.WARN);
	assert.match(result.notice, /\[AHH\]\[WARN\]/);
});

test('75% requests a handoff', () => {
	const result = evaluatePressure({ pressureTokens: 75000, contextWindow: 100000 }, cfg);
	assert.equal(result.tier, TIERS.HANDOFF);
	assert.match(result.notice, /save --task/);
});

test('85% enters protection', () => {
	const result = evaluatePressure({ pressureTokens: 85000, contextWindow: 100000 }, cfg);
	assert.equal(result.tier, TIERS.PROTECT);
	assert.match(result.notice, /保护区间/);
});

test('missing window degrades to UNKNOWN, not a guess', () => {
	const result = evaluatePressure({ pressureTokens: 75000 }, cfg);
	assert.equal(result.tier, TIERS.UNKNOWN);
	assert.equal(result.ratio, null);
	assert.equal(result.source, 'UNKNOWN');
});

test('projection-only reading is marked ESTIMATED', () => {
	const result = evaluatePressure({ projectedTokens: 80000, contextWindow: 100000 }, cfg);
	assert.equal(result.source, 'ESTIMATED');
	assert.equal(result.tier, TIERS.HANDOFF);
});

test('same tier never notifies twice', () => {
	const evaluated = evaluatePressure({ pressureTokens: 76000, contextWindow: 100000 }, cfg);
	const first = decide(evaluated, {}, cfg);
	assert.equal(first.notify, true);
	const second = decide(evaluatePressure({ pressureTokens: 77000, contextWindow: 100000 }, cfg), first.state, cfg);
	assert.equal(second.notify, false);
});

test('a rising tier notifies again', () => {
	const first = decide(evaluatePressure({ pressureTokens: 76000, contextWindow: 100000 }, cfg), {}, cfg);
	const second = decide(evaluatePressure({ pressureTokens: 87000, contextWindow: 100000 }, cfg), first.state, cfg);
	assert.equal(second.notify, true);
	assert.equal(second.tier, TIERS.PROTECT);
});

test('compaction (dropping below reset) re-arms the latch', () => {
	const state = { armed: TIERS.PROTECT };
	const reset = decide(evaluatePressure({ pressureTokens: 20000, contextWindow: 100000 }, cfg), state, cfg);
	assert.equal(reset.state.armed, 0);
	assert.equal(reset.notify, false);
	const again = decide(evaluatePressure({ pressureTokens: 66000, contextWindow: 100000 }, cfg), reset.state, cfg);
	assert.equal(again.notify, true);
});

test('resume pointer names the file and forbids blind reuse', () => {
	const text = resumeNotice(['demo-task'], '.handoff/demo-task/CURRENT.md');
	assert.match(text, /demo-task/);
	assert.match(text, /独立复核/);
	assert.equal(resumeNotice([]), '');
});

test('parseMeta reads the ahh-meta block and tolerates garbage', () => {
	const meta = parseMeta('<!-- AHH/1 -->\n\n```ahh-meta\n{"protocol":"ahh/1","task_id":"doubao-r4b","status":"PASS","revision":1,"generated_by":"doubao"}\n```\n\n# Handoff\n');
	assert.equal(meta.protocol, 'ahh/1');
	assert.equal(meta.generated_by, 'doubao');
	assert.equal(parseMeta('# no meta here'), null);
	assert.equal(parseMeta('```ahh-meta\n{broken\n```'), null);
	assert.equal(parseMeta(undefined), null);
	assert.equal(parseMeta('```ahh-meta\n[1,2]\n```'), null);
});

test('newest handoff wins over alphabetical order', () => {
	const entries = [
		{ name: 'doubao-r4a', mtime: 1000, revision: 1 },
		{ name: 'doubao-r4b', mtime: 2000, revision: 1 },
	];
	assert.deepEqual(orderTaskEntries(entries), ['doubao-r4b', 'doubao-r4a']);
	// Equal mtimes fall back to the higher revision, then the name.
	assert.deepEqual(
		orderTaskEntries([
			{ name: 'b-task', mtime: 5, revision: 1 },
			{ name: 'a-task', mtime: 5, revision: 2 },
		]),
		['a-task', 'b-task'],
	);
	assert.deepEqual(orderTaskEntries([]), []);
	assert.deepEqual(orderTaskEntries(null), []);
});

test('resume pointer states the recorded status instead of assuming PASS', () => {
	const pass = resumeNotice(['doubao-r4b'], '.handoff/doubao-r4b/CURRENT.md', {
		protocol: 'ahh/1',
		status: 'PASS',
		revision: 1,
		generated_by: 'doubao',
	});
	assert.match(pass, /协议 ahh\/1/);
	assert.match(pass, /status=PASS/);
	assert.match(pass, /revision 1/);
	assert.match(pass, /来源 doubao/);
	assert.match(pass, /独立复核/);

	const blocked = resumeNotice(['t'], '.handoff/t/CURRENT.md', { protocol: 'ahh/1', status: 'BLOCKED', revision: 2, generated_by: 'dsh' });
	assert.match(blocked, /status=BLOCKED/);
	assert.match(blocked, /不是已验收结论/);
	assert.doesNotMatch(blocked, /标记为 PASS 的内容/);
});
