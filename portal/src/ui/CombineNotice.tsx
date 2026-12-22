import { usePortal } from '../state';

/** Why combining tables still uses the sample next to the real catalog, and what works instead. */
export function CombineNotice() {
  const { tables } = usePortal();
  const ready = [...tables.values()].filter((table) => table.ask);
  return (
    <>
      {' '}
      Combining needs the clean tables. Some hold personal data, and the owner of the platform has not decided
      yet who may ask them.{' '}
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
