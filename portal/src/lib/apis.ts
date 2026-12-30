import type { Column, PublishedApi, Table } from '../types';
import { showDay } from '../ui/format';

/** Whether any version still answers. A stopped one does not count as ended: it comes back. */
export const answers = (api: PublishedApi) => api.versions.some((version) => !version.ended);

/** What somebody has to know before they use it; empty when there is nothing. */
export function stateOf(api: PublishedApi): string {
  const last = api.versions[0]?.lastDay;
  if (!answers(api)) return 'Ended';
  if (api.stopped) return 'Stopped for now';
  return last ? `Ends on ${showDay(last)}` : '';
}

/** A gold table that somebody described and that has shared numbers: an API gives nothing else. */
export const canGive = (table: Table) =>
  table.layer === 'gold' && table.described === true && (table.numbers ?? []).length > 0;

/** The names and dates that every one of these numbers may be split by, and that say nothing about a person. */
export const splitsFor = (table: Table, numbers: string[]): Column[] => {
  const chosen = (table.numbers ?? []).filter(({ name }) => numbers.includes(name));
  return table.columns.filter(
    ({ name, stored, personal }) =>
      (stored === 'varchar' || stored === 'date') &&
      !personal &&
      !name.startsWith('_') &&
      chosen.every(({ splitBy }) => splitBy.includes(name)),
  );
};

/** Two currencies are never added up, so an application must be able to split by it. */
export const needsCurrency = (table: Table, numbers: string[], splitBy: string[]) =>
  (table.numbers ?? []).some(({ name, unit }) => numbers.includes(name) && unit === 'amount') &&
  !splitBy.includes('currency');
