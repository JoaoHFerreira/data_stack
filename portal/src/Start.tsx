import { useCallback, useEffect, useState } from 'react';
import { App } from './App';
import { hasServer, readCatalog, ServerError } from './connection';
import { PortalProvider } from './state';
import type { Catalog } from './types';
import { Closed } from './ui/Closed';
import { NoConnection } from './ui/NoConnection';

type Found = { catalog?: Catalog; time: number } | { error: Error };

/** First the catalog, then the page. Somebody else at the same computer starts here again. */
export function Start() {
  const [found, setFound] = useState<Found | null>(null);
  const start = useCallback(() => {
    if (!hasServer()) return setFound({ time: 0 });
    readCatalog().then(
      (catalog) => setFound({ catalog, time: Date.now() }),
      (error: Error) => setFound({ error }),
    );
  }, []);
  useEffect(start, [start]);
  if (!found) return null;
  if ('error' in found) {
    // Never the sample instead: somebody would take it for real.
    const { error } = found;
    return error instanceof ServerError && [401, 403].includes(error.status) ? (
      <Closed reason={error.message} onRetry={start} />
    ) : (
      <NoConnection reason={error.message} onRetry={start} />
    );
  }
  return (
    <PortalProvider key={found.time} catalog={found.catalog}>
      <App onSignedOut={start} />
    </PortalProvider>
  );
}
