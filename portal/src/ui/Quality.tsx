// What the checks of a table found, in its last run and on each of the last days.
import type { Check, Table } from '../types';
import { count, showDay } from './format';

const DAYS = Array.from({ length: 14 }, (_, index) => 13 - index);

type Run = Table['lastRun'];

/** A rule that had no row to look at did not pass. */
const sawNothing = (check: Check, run: Run) => check.failed === 0 && run?.why === 'no rows';

export function checkState(check: Check, run: Run): 'bad' | 'warn' | 'unknown' | '' {
  if (check.failed) return check.warning ? 'warn' : 'bad';
  return check.failed === undefined || sawNothing(check, run) ? 'unknown' : '';
}

export function checkText(check: Check, run: Run): string | undefined {
  if (check.failed === undefined) return check.action;
  if (sawNothing(check, run)) return 'No rows to check';
  if (check.failed === 0) return 'All rows pass';
  // A stopped run writes nothing, so it set no row aside either.
  const what = check.aside === false || run?.stopped ? 'broke this rule' : 'set aside';
  return `${count(check.failed, 'row')} ${what} in the last ${run?.beside ? 'check' : 'run'}`;
}

const STOPPED = {
  check: 'A check stopped it',
  limit: 'More rows were rejected than the limit allows',
  'no rows': 'The run found no rows',
};

const NO_RESULT = {
  run: 'No result of a run in the last 14 days.',
  beside: 'Not checked in the last 14 days. The nightly check may be switched off.',
};

export function CheckDays({ table }: { table: Table }) {
  if (table.noResults) return <p className="quiet">{table.noResults}</p>;
  // The sample has a result for every day.
  const ran = table.ranDays ?? DAYS;
  const bad = table.badDays ?? [];
  const stopped = table.stoppedDays ?? [];
  const warned = table.warnDays ?? [];
  const { lastRun } = table;
  const daysAgo = Math.min(...ran);
  return (
    <>
      {table.ranDays && !lastRun && <p>{NO_RESULT[table.format === 'delta' ? 'beside' : 'run']}</p>}
      {lastRun?.beside && (
        <p>
          Last check: {showDay(lastRun.at)}
          {daysAgo > 1 &&
            `, ${count(daysAgo, 'day')} ago. It should run every night, so the table may have changed`}
          .{lastRun.error && ' It found an error. The table goes on as it is.'}
        </p>
      )}
      {lastRun && !lastRun.beside && (
        <p>
          Last run with results: {showDay(lastRun.at)}.{' '}
          {lastRun.rejected === null
            ? `The checks read ${count(lastRun.rowsOut ?? 0, 'row')}.`
            : `${count(lastRun.rejected ?? 0, 'row')} of ${count(lastRun.rowsIn ?? 0, 'row')} rejected.`}
          {lastRun.stopped &&
            ` ${lastRun.why ? STOPPED[lastRun.why] : 'The run was stopped'}, so the table was not changed.`}
        </p>
      )}
      <p className="days">
        <span>Last 14 days</span>
        {DAYS.map((day) => {
          const state = bad.includes(day)
            ? 'bad'
            : warned.includes(day)
              ? 'warn'
              : ran.includes(day)
                ? ''
                : 'none';
          const when = day === 0 ? 'Today' : `${count(day, 'day')} ago`;
          const failed = stopped.includes(day) ? 'a run was stopped' : 'a check failed';
          const what = { bad: failed, warn: 'a warning', none: 'no result', '': 'all passed' }[state];
          return <i key={day} className={state} title={`${when}: ${what}`} />;
        })}
        <small>
          {count(bad.length, 'day')} with a failed check{stopped.length > 0 && ' or a stopped run'}
          {warned.length > 0 && `, ${count(warned.length, 'day')} with a warning`}
          {ran.length < DAYS.length && `, ${count(DAYS.length - ran.length, 'day')} with no result (grey)`}
        </small>
      </p>
    </>
  );
}
