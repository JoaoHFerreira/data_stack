import type { SharedNumber, Table } from '../types';

const UNITS: Record<string, string> = {
  share: 'A share, shown as a percentage',
  count: 'A count',
  amount: 'An amount of money',
};

/** The numbers of a gold table that have one definition for everybody. What they mean, not their values. */
export function SharedNumbers({ table }: { table: Table }) {
  const numbers = table.numbers ?? [];
  if (numbers.length === 0 && !table.numbersUnread) return null;
  const titleOf = (name: string) => table.columns.find((column) => column.name === name)?.title ?? name;
  return (
    <section>
      <h2>Numbers with one meaning</h2>
      {numbers.length > 0 && (
        <p>Each of these is defined once. A dashboard that takes it by its name shows the same number.</p>
      )}
      {table.numbersUnread && (
        <p className="notice warn">
          A file with a number could not be read, so one may be missing here. The home page names the file.
        </p>
      )}
      {numbers.map((number) => (
        <article key={number.name} className="number">
          <h3>{number.title}</h3>
          <p>{number.meaning}</p>
          <dl className="facts">
            <div>
              <dt>Unit</dt>
              <dd>{UNITS[number.unit] ?? number.unit}</dd>
            </div>
            <div>
              <dt>Owner</dt>
              <dd>{number.owner}</dd>
            </div>
            <div>
              <dt>Can be split by</dt>
              <dd>{number.splitBy.map(titleOf).join(', ') || 'Nothing'}</dd>
            </div>
          </dl>
          <Rule rule={number.rule} />
        </article>
      ))}
    </section>
  );
}

function Rule({ rule }: { rule: SharedNumber['rule'] }) {
  return (
    <details>
      <summary>The rule behind it</summary>
      <p>
        <strong>{rule.title}</strong>
      </p>
      {rule.text.map((paragraph) => (
        <p key={paragraph}>{paragraph}</p>
      ))}
      <p>
        <small>
          The whole rule is in <code>{rule.file}</code>.
        </small>
      </p>
    </details>
  );
}
