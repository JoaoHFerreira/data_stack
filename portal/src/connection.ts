import type { Catalog } from './types';

/** The server marks the page it sends. A page opened as a file has nobody to ask, and shows the sample. */
export const hasServer = () => document.documentElement.dataset.server === 'yes';

/** The real catalog. Fails with a sentence that a person can read. */
export async function readCatalog(): Promise<Catalog> {
  let answer: Response;
  try {
    answer = await fetch('api/catalog');
  } catch {
    throw new Error('The server of the portal does not answer.');
  }
  const content = await answer.json().catch(() => null);
  if (!answer.ok || !content) {
    throw new Error(content?.error ?? `The server of the portal answered with an error (${answer.status}).`);
  }
  return content;
}
