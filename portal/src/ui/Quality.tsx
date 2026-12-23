// What the checks of a table found, in its last run and on each of the last days.
import type { Check, Table } from '../types';
import { count, showDay } from './format';

const DAYS = Array.from({ length: 14 }, (_, index) => 13 - index);

export function checkText(check: Check): string | undefined {
  if (check.failed === undefined) return check.action;
  if (check.failed === 0) return 'All rows pass';
  const what = check.aside === false ? 'broke this rule' : 'set aside';
  return `${count(check.failed, 'row')} ${what} in the last run`;
}

export function CheckDays({ table }: { table: Table }) {
  if (table.noResults) return <p className="quiet">{table.noResults}</p>;
  // The sample has a result for every day.
  const ran = table.ranDays ?? DAYS;
  const bad = table.badDays ?? [];
  const { lastRun } = table;
  return (
    <>
      {table.ranDays && !lastRun && <p>No result of a run in the last 14 days.</p>}
      {lastRun && (
        <p>
          Last run with results: {showDay(lastRun.at)}.{' '}
          {lastRun.rejected === null
            ? `The checks read ${count(lastRun.rowsOut ?? 0, 'row')}.`
            : `${count(lastRun.rejected, 'row')} of ${count(lastRun.rowsIn ?? 0, 'row')} rejected.`}
          {lastRun.stopped && ' A check stopped it, so the table was not changed.'}
        </p>
      )}
      <p className="days">
        <span>Last 14 days</span>
        {DAYS.map((day) => {
          const state = bad.includes(day) ? 'bad' : ran.includes(day) ? '' : 'none';
          const when = day === 0 ? 'Today' : `${count(day, 'day')} ago`;
          const what = { bad: 'a check failed', none: 'no result', '': 'all passed' }[state];
          return <i key={day} className={state} title={`${when}: ${what}`} />;
        })}
        <small>
          {count(bad.length, 'day')} with a failed check
          {ran.length < DAYS.length && `, ${count(DAYS.length - ran.length, 'day')} with no result (grey)`}
        </small>
      </p>
    </>
  );
}
