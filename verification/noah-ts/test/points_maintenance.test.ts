import test from 'node:test';
import assert from 'node:assert/strict';
import { evaluatePoints } from '../src/points.ts';

// Independent TypeScript scenarios for the V2.3 maintenance deposit.
const R = 1_000_000_000n;
const E = 1000n * R;
const CREDIT = 1, OBLIGATION = 2, MAINTENANCE = 3;
// Deliberately non-address labels; the scoring fixture only needs distinct identities.
const KEYS = Array.from({length: 12}, (_, uid) => 'TestSeat' + '1'.repeat(39) + 'ABCDEFGHJKLM'[uid]);

type Day = [bigint, bigint, bigint]; // paid, SN82 NOAH, foreign NOAH-equivalent
type Shape = {oldNoah?: bigint; day3?: [bigint, bigint]; day4?: [bigint, bigint]; day1Paid?: bigint; day2Paid?: bigint; day2Deposit?: bigint; day3Paid?: bigint};
function history(s: Shape): Day[] {
  const day3 = s.day3 ?? [0n, R], day4 = s.day4 ?? [0n, 0n];
  return [[0n, s.oldNoah ?? 0n, 0n], [s.day1Paid ?? 10n * R, 0n, 0n], [s.day2Paid ?? E, 0n, s.day2Deposit ?? R],
          [s.day3Paid ?? 0n, day3[0], day3[1]], [0n, day4[0], day4[1]]];
}

// name: shape, migrated balance, expected streak on day 3, on day 4
const CASES: [string, Shape, bigint, bigint, bigint][] = [
  ['qualifies_with_minimum', {oldNoah: 200n * R, day4: [0n, R]}, 300n * R, 2n, 2n],
  ['exactly_at_the_line', {oldNoah: 99n * R}, 300n * R, 2n, 2n],
  ['one_rao_below_the_line', {oldNoah: 99n * R - 1n}, 300n * R, 0n, 0n],
  ['below_the_line', {oldNoah: 0n}, 300n * R, 0n, 0n],
  ['just_under_minimum', {oldNoah: 200n * R, day3: [0n, 999_999_999n]}, 300n * R, 0n, 0n],
  ['due_zero_keeps_streak', {oldNoah: 200n * R, day2Paid: 0n, day3: [0n, 0n]}, 300n * R, 1n, 1n],
  ['never_earned', {oldNoah: 200n * R, day1Paid: 0n, day2Paid: 0n, day2Deposit: 0n, day3: [0n, R]}, 0n, 0n, 0n],
  ['negative_end_balance', {oldNoah: 200n * R}, 0n, 0n, 0n],
  ['catch_up_day_full_due', {oldNoah: 200n * R, day2Deposit: 0n, day3: [0n, 101n * R]}, 0n, 1n, 1n],
  ['post_switch_noah_only', {oldNoah: 200n * R, day3: [5n * R, 0n]}, 300n * R, 0n, 0n],
  ['post_switch_noah_not_in_line', {oldNoah: 0n, day3: [1_000_000n * R, R]}, 300n * R, 0n, 0n],
  ['ratio_falls_below_mid_run', {oldNoah: 100n * R, day3Paid: E, day4: [0n, R]}, 300n * R, 2n, 0n],
];

function fixture(evalDay: number, maintenance: number | null = MAINTENANCE): string {
  const hotkeys: Record<string, string> = {};
  const receipts: any[] = [];
  const miners = CASES.map(([, shape], uid) => {
    hotkeys[String(uid)] = KEYS[uid];
    const days: Record<string, any> = {};
    history(shape).slice(0, evalDay + 1).forEach(([paid, noah, foreign], day) => {
      days[String(day)] = {paidRao: String(paid), paidLockedArrivalRao: '0', payUnlockedRao: '0',
        noahDepositRao: String(noah), foreignDepositNoahEquivRao: String(foreign), noFault: false};
      if (day > 0 && foreign > 0n) {
        const hash = '0x' + (uid.toString(16).padStart(2, '0') + day.toString(16).padStart(2, '0')).padEnd(64, '0');
        receipts.push({receipt_id: '0x' + 'a'.repeat(64) + '/' + hash + '/0', coldkey: KEYS[uid], origin_hotkey: KEYS[uid],
          destination_hotkey: KEYS[uid], block: 1, block_hash: hash, day, event_ordinal: 0, extrinsic_index: 0,
          token_netuid: 0,
          amount_rao: String(foreign), status: 'accepted', reason: 'daily-reference',
          credit_rao: String(foreign), reference_proof: {path: 'points-reference-proofs/' + 'e'.repeat(64) + '.json', sha256: 'e'.repeat(64)}});
      }
    });
    return {coldkey: KEYS[uid], uid, holdRao: '0', firstActivityDay: '0', entryDepositRao: '0', registrationDay: '0', days};
  });
  const raw: any = {
    schema: 'noah-points-fixture/3', name: 'points-test', dayEpochTs: '0', evalDay: String(evalDay),
    dials: {targetFp: '500000000', harshness: 2, capFp: '2000000000', halfLifeDays: '45', streakCeilingFp: '2000000000', streakRampDays: '90', ongoingHoldRao: '0'},
    miners, pointsReceipts: receipts, pointsPricing: {}, pointsHotkeys: hotkeys, pointsOwners: {...hotkeys},
    pointsPricingBoundary: {anchor: {block: 1, hash: '0x' + '1'.repeat(64)}, effectiveBlock: 2, policySha256: 'a'.repeat(64),
      predecessorPolicySha256: 'b'.repeat(64), emaSource: 'SubnetMovingPrice', genesis: '0x' + 'a'.repeat(64), nativeNetuid: 82},
    pointsRules: {base: 20, contribution: 40, target: 50, bonusAt: 75, maturityStart: 1, maturityDays: 90, maturityCurve: 2, consistency: 40, consistencyDays: 30, consistencyCurve: 2, debtKeep: 50, debtZero: 2},
    pointsExcludedUids: [], pointsNoahCreditSwitchDay: CREDIT, pointsObligationSwitchDay: OBLIGATION,
    pointsMigration: {policySha256: 'c'.repeat(64), cutoffDay: 0, balances: CASES.map(([, , balance], uid) => ({uid, coldkey: KEYS[uid], balanceRao: String(balance)}))},
  };
  if (maintenance !== null && evalDay >= maintenance) {
    raw.pointsMaintenanceDepositDay = maintenance;
    // Every seat registered on day 0, before the switch: full history.
    raw.pointsCurrentRegistrationDays = Object.fromEntries(CASES.map((_, uid) => [String(uid), 0]));
    // Every seat sent an on-time forecast commit every day from the switch.
    raw.pointsForecastCommits = Object.fromEntries(CASES.map((_, uid) => [String(uid), Array(evalDay - maintenance + 1).fill(1)]));
  }
  return JSON.stringify(raw);
}

const streaks = (out: any) => out.miners.map((m: any) => m.state.streak as bigint);

for (const evalDay of [3, 4]) {
  test(`maintenance deposit cases on day ${evalDay}`, () => {
    const out = evaluatePoints(fixture(evalDay));
    assert.equal(out.policy, 'noah-points-204040-90d-no-pool/8');
    const want = CASES.map(c => (evalDay === 3 ? c[3] : c[4]));
    assert.deepEqual(Object.fromEntries(CASES.map((c, i) => [c[0], streaks(out)[i]])), Object.fromEntries(CASES.map((c, i) => [c[0], want[i]])));
  });
  test(`only streak, its points and the maturity cut change on day ${evalDay}`, () => {
    const on = evaluatePoints(fixture(evalDay)).miners, off = evaluatePoints(fixture(evalDay, null)).miners;
    type StateKey = keyof (typeof off)[number]['state'];
    const unchanged: StateKey[] = ['earned', 'contributed', 'balance', 'missed', 'contribution', 'baseline'];
    on.forEach((m, i) => {
      for (const k of unchanged)
        assert.equal(m.state[k], off[i].state[k], `${CASES[i][0]} ${k}`);
      // The daily requirement can only cut qualified days and maturity.
      assert.ok(m.state.qualified <= off[i].state.qualified && m.state.maturity <= off[i].state.maturity, CASES[i][0]);
      if (m.state.streak === off[i].state.streak && m.state.qualified === off[i].state.qualified) assert.deepEqual(m, off[i]);
    });
    assert.equal(off[0].state.streak, 0n);
  });
}

test('gate off keeps V2.2 policy and no field before the effective day', () => {
  assert.equal(evaluatePoints(fixture(4, null)).policy, 'noah-points-204040-90d-no-pool/7');
  assert.ok(!('pointsMaintenanceDepositDay' in JSON.parse(fixture(2))));
  assert.equal(evaluatePoints(fixture(2)).policy, 'noah-points-204040-90d-no-pool/7');
});

test('maintenance day must follow the obligation switch', () => {
  for (const bad of [OBLIGATION, OBLIGATION - 1, true, '3', -1, 1.5]) {
    const raw = JSON.parse(fixture(4));
    raw.pointsMaintenanceDepositDay = bad;
    assert.throws(() => evaluatePoints(JSON.stringify(raw)));
  }
  const raw = JSON.parse(fixture(4));
  delete raw.pointsObligationSwitchDay;
  assert.throws(() => evaluatePoints(JSON.stringify(raw)));
});

// Policy /8 registration start: a seat registered on or after the maintenance
// day is scored only from that day.
const withRegistration = (evalDay: number, days: Record<string, unknown>) => {
  const raw = JSON.parse(fixture(evalDay));
  Object.assign(raw.pointsCurrentRegistrationDays, days);
  return JSON.stringify(raw);
};

test('registration before the maintenance day keeps full history', () => {
  const all = Object.fromEntries(CASES.map((_, uid) => [String(uid), MAINTENANCE - 1]));
  assert.deepEqual(evaluatePoints(withRegistration(4, all)), evaluatePoints(fixture(4)));
});

test('registration on or after the maintenance day starts history there', () => {
  // qualifies_with_minimum: day 3 pays nothing; day 4 deposits 1 NOAH-equivalent.
  const fresh = evaluatePoints(withRegistration(4, {'0': 4})).miners[0].state;
  assert.equal(fresh.earned, 0n);
  assert.equal(fresh.contributed, R);
  assert.equal(fresh.balance, R);
  assert.equal(fresh.qualified, 0n);
  assert.equal(fresh.streak, 0n);
  assert.equal(fresh.missed, 0n);
  const full = evaluatePoints(fixture(4)).miners[0].state;
  assert.ok(full.earned > 0n && full.balance > R);
  // Day R-1 earnings create no obligation on R.
  const ratio = evaluatePoints(withRegistration(4, {'11': 4})).miners[11].state; // day 3 paid E
  assert.equal(ratio.earned, 0n);
  assert.equal(ratio.missed, 0n);
});

test('registration after the closed day is refused', () => {
  assert.throws(() => evaluatePoints(withRegistration(4, {'2': 5})), /invalid current registration days/);
  // Registered on the scored day itself is accepted.
  const s = evaluatePoints(withRegistration(4, {'2': 4})).miners[2].state;
  assert.equal(s.earned, 0n);
  assert.equal(s.missed, 0n);
});

test('a registration key naming two uids is refused', () => {
  const raw = JSON.parse(fixture(4));
  const days = raw.pointsCurrentRegistrationDays;
  delete days['0'];
  delete days['1'];
  days['0,1'] = 0;
  assert.throws(() => evaluatePoints(JSON.stringify(raw)), /invalid current registration days/);
});

test('current registration days are required and exact on maintenance days', () => {
  const bad: ((raw: any) => void)[] = [
    raw => { delete raw.pointsCurrentRegistrationDays; },
    raw => { raw.pointsCurrentRegistrationDays['99'] = 0; },
    raw => { delete raw.pointsCurrentRegistrationDays['0']; },
    raw => { raw.pointsCurrentRegistrationDays['0'] = -1; },
    raw => { raw.pointsCurrentRegistrationDays['0'] = 1.5; },
    raw => { raw.pointsCurrentRegistrationDays['0'] = '4'; },
    raw => { raw.pointsCurrentRegistrationDays['0'] = true; },
    raw => { raw.pointsCurrentRegistrationDays = []; },
    raw => { delete raw.pointsMaintenanceDepositDay; },
  ];
  for (const change of bad) {
    const raw = JSON.parse(fixture(4));
    change(raw);
    assert.throws(() => evaluatePoints(JSON.stringify(raw)));
  }
  const early = JSON.parse(fixture(2));
  early.pointsCurrentRegistrationDays = {};
  assert.throws(() => evaluatePoints(JSON.stringify(early)));
});

// Policy /8 daily requirement:
// each day after the current registration day needs an on-time forecast commit
// (null: no round, skipped) and a real deposit; a miss cuts maturity to 80%.
const curve = (q: bigint) => 10000n + 990000n * (q > 1n ? (q - 1n < 89n ? q - 1n : 89n) : 0n) ** 2n / 7921n;
const withCommits = (evalDay: number, commits: Record<string, unknown>, registration: Record<string, number> = {}) => {
  const raw = JSON.parse(fixture(evalDay));
  Object.assign(raw.pointsForecastCommits, commits);
  Object.assign(raw.pointsCurrentRegistrationDays, registration);
  return JSON.stringify(raw);
};

test('a missed forecast commit cuts qualified days along the maturity curve', () => {
  const met = evaluatePoints(fixture(4)).miners;
  const missed = evaluatePoints(withCommits(4, {'0': [1, 0]})).miners;
  assert.ok(met[0].state.qualified >= 1n);
  assert.ok(missed[0].state.qualified < met[0].state.qualified);
  for (const m of [...met, ...missed]) assert.equal(m.state.maturity, curve(m.state.qualified));
  // 80% of the maturity before the day, rounded down along the curve.
  const before = evaluatePoints(fixture(3)).miners[0].state.maturity;
  assert.ok(curve(missed[0].state.qualified) <= before * 8n / 10n || missed[0].state.qualified === 0n);
  assert.deepEqual(missed.slice(1), met.slice(1));
});

test('a no-round day skips only the forecast part', () => {
  const all = Object.fromEntries(CASES.map((_, uid) => [String(uid), [1, null]]));
  const missedAll = Object.fromEntries(CASES.map((_, uid) => [String(uid), [1, 0]]));
  assert.deepEqual(evaluatePoints(withCommits(4, all)), evaluatePoints(fixture(4)));
  assert.notDeepEqual(evaluatePoints(withCommits(4, missedAll)), evaluatePoints(fixture(4)));
});

test('the registration day itself has no requirement', () => {
  assert.deepEqual(evaluatePoints(withCommits(4, {'0': [1, 0]}, {'0': 4})),
                   evaluatePoints(withCommits(4, {}, {'0': 4})));
});

test('forecast commits are required and exact on maintenance days', () => {
  const bad: ((raw: any) => void)[] = [
    raw => { delete raw.pointsForecastCommits; },
    raw => { raw.pointsForecastCommits['99'] = [1, 1]; },
    raw => { delete raw.pointsForecastCommits['0']; },
    raw => { raw.pointsForecastCommits['0'] = [1]; },
    raw => { raw.pointsForecastCommits['0'] = [1, 1, 1]; },
    raw => { raw.pointsForecastCommits['0'] = [1, 2]; },
    raw => { raw.pointsForecastCommits['0'] = [1, true]; },
    raw => { raw.pointsForecastCommits['0'] = [1, '1']; },
    raw => { raw.pointsForecastCommits['0'] = [1, null]; },  // null for one seat only
    raw => { raw.pointsForecastCommits = []; },
  ];
  for (const change of bad) {
    const raw = JSON.parse(fixture(4));
    change(raw);
    assert.throws(() => evaluatePoints(JSON.stringify(raw)), /forecast commits/);
  }
  const early = JSON.parse(fixture(2));
  early.pointsForecastCommits = {};
  assert.throws(() => evaluatePoints(JSON.stringify(early)));
});
