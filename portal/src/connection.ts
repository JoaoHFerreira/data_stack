import type { Catalog } from './types';

/** The server marks the page it sends. A page opened as a file has nobody to ask, and shows the sample. */
export const hasServer = () => document.documentElement.dataset.server === 'yes';

/** Fails with a sentence that a person can read. */
export async function askServer<T>(path: string, body?: string, signal?: AbortSignal): Promise<T> {
  let answer: Response;
  try {
    const headers = { 'Content-Type': 'application/json' };
    answer = await fetch(path, body === undefined ? { signal } : { method: 'POST', body, headers, signal });
  } catch {
    throw new Error('The server of the portal does not answer.');
  }
  const content = await answer.json().catch(() => null);
  if (!answer.ok || !content) {
    throw new Error(content?.error ?? `The server of the portal answered with an error (${answer.status}).`);
  }
  return content;
}

export const readCatalog = () => askServer<Catalog>('api/catalog');
