import { TERMS } from '../samples/catalog';
import { usePortal } from '../state';

const GUIDES: { want: string; steps: [text: string, route: string][] }[] = [
  {
    want: 'I need a number for a meeting',
    steps: [
      ['Search for it under Data', 'data'],
      ['Read its meaning, and look for a warning at the top', 'table-gold-delivery-performance'],
      ['Press Explain to see the rows behind it', 'table-gold-daily-sales'],
    ],
  },
  {
    want: 'I need a table that does not exist',
    steps: [
      ['Combine tables that we have', 'create-gold'],
      ['Or bring a table or a file in', 'create-pipeline'],
      ['Or ask, if you do not know where it is', 'create-table'],
    ],
  },
  {
    want: 'I want to train a model',
    steps: [
      ['Say who you are, at the top: Data scientist', 'home'],
      ['Open a clean table and copy the Python lines', 'table-silver-orders'],
      ['Ask for access if personal data is hidden', 'table-silver-customers'],
    ],
  },
  {
    want: 'My app needs data',
    steps: [
      ['Choose a ready-to-use table', 'table-gold-daily-sales'],
      ['Choose fields and filters, and try the answer', 'create-api'],
      ['Follow the request, then collect the key', 'requests'],
    ],
  },
];

export function Help() {
  const { tables } = usePortal();
  return (
    <div className="page">
      <header className="head">
        <h1>Help</h1>
        <p>Short guides, and the words we all use in the same way.</p>
      </header>
      <div className="guides">
        {GUIDES.map(({ want, steps }) => (
          <section key={want}>
            <h2>{want}</h2>
            <ol>
              {steps.map(([text, route]) => (
                <li key={text}>
                  <a href={`#${route}`}>{text}</a>
                </li>
              ))}
            </ol>
          </section>
        ))}
      </div>
      <section>
        <h2>Our words</h2>
        <dl className="terms">
          {TERMS.map(({ term, meaning, table }) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>
                {meaning} {table && <a href={`#table-${table}`}>{tables.get(table)?.title}</a>}
              </dd>
            </div>
          ))}
        </dl>
      </section>
    </div>
  );
}
