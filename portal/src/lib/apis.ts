import type { PublishedApi } from '../types';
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
