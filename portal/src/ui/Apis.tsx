import { stateOf } from '../lib/apis';
import type { PublishedApi } from '../types';

/** APIs as a list: on the page of their table, and in the search. */
export function ApiList({ title, apis }: { title: string; apis: PublishedApi[] }) {
  if (apis.length === 0) return null;
  return (
    <section>
      <h2>{title}</h2>
      <ul className="rows">
        {apis.map((api) => (
          <li key={api.id}>
            <a href={`#${api.id}`}>{api.title}</a>
            <span>{stateOf(api)}</span>
            <small>{api.meaning}</small>
          </li>
        ))}
      </ul>
    </section>
  );
}
