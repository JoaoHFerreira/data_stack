import { usePortal } from '../state';

/** Why combining tables still uses the sample next to the real catalog, and what works instead. */
export function CombineNotice() {
  const { tables } = usePortal();
  const ready = [...tables.values()].filter((table) => table.ask);
  return (
    <>
      {' '}
      Combining needs the clean tables. Those without personal data can be asked, but this page is not
      connected to them yet.{' '}
      {ready.length > 0 && (
        <>
          What you can already ask with real numbers:{' '}
          {ready.map((table, index) => (
            <span key={table.id}>
              {index > 0 && ', '}
              <a href={`#table-${table.id}`}>{table.title}</a>
            </span>
          ))}
          .
        </>
      )}
    </>
  );
}
