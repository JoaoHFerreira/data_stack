import type { ReactNode } from 'react';
import { usePortal } from '../state';
import type { Part } from '../types';

/** In the place of what a tool would show. The text goes on after "Not connected yet:" or the reason. */
export function NoTool({ part, children }: { part: Part; children: ReactNode }) {
  const reason = usePortal().away(part);
  return (
    <p className={reason ? 'notice warn' : 'notice'}>
      {reason ? `Cannot be read now. ${reason} Missing here: ` : 'Not connected yet: '}
      {children}
    </p>
  );
}
