import { useState } from 'react';
import { answers, stateOf } from '../lib/apis';
import { usePortal } from '../state';
import type { ApiVersion, PublishedApi, Table } from '../types';
import { showDay } from '../ui/format';
import { Code, Empty } from '../ui/parts';

/** Where the program listens when nobody chose something else: api/README.md. */
const HOME = 'http://localhost:8200';

export function ApiPage({ id }: { id: string }) {
  const { catalog, tables } = usePortal();
  const all = catalog?.apis ?? [];
  const api = all.find((one) => one.id === `api-${id}`);
  if (!api) {
    return (
      <div className="page">
        <Empty>
          This API does not exist. <a href="#data">See all data</a>
        </Empty>
      </div>
    );
  }
  const table = tables.get(api.table);
  return (
    <div className="page">
      <header className="head">
        <p className="meta">
          <span className="tag api">API for programs</span>
          <code>/data/{api.name}</code>
        </p>
        <h1>{api.title}</h1>
        <p>{api.meaning}</p>
      </header>
      <State api={api} next={all.find((one) => one.name === api.instead)} />
      <dl className="facts">
        <div>
          <dt>Owner</dt>
          <dd>{api.owner}</dd>
        </div>
        <div>
          <dt>Made from</dt>
          <dd>{table ? <a href={`#table-${table.id}`}>{table.title}</a> : <code>{api.path}</code>}</dd>
        </div>
        <div>
          <dt>Who can ask</dt>
          <dd>Only programs on the computer where it runs. Keys for others do not exist yet</dd>
        </div>
      </dl>
      {answers(api) && (
        <div className="buttons">
          <a className="button" href={`#lineage-${api.id}`}>
            See where it comes from
          </a>
        </div>
      )}
      {api.example && <Example path={api.example} />}
      {api.versions.map((version) => (
        <Version key={version.version} version={version} table={table} />
      ))}
    </div>
  );
}

function State({ api, next }: { api: PublishedApi; next: PublishedApi | undefined }) {
  const state = stateOf(api);
  const ends = api.versions[0]?.lastDay;
  if (!state) return null;
  return (
    <p className="notice warn">
      <strong>{answers(api) || !ends ? state : `Ended on ${showDay(ends)}`}.</strong>{' '}
      {api.stopped && `It gives no data. Why: ${api.stopped} `}
      {api.stopped && ends && `And it ends on ${showDay(ends)}. `}
      {next && (
        <>
          Use <a href={`#${next.id}`}>{next.title}</a> in its place.
        </>
      )}
      {api.insteadHidden && `Something that you may not see takes its place: ask ${api.owner}.`}
      {ends && !api.instead && !api.insteadHidden && `Nothing takes its place. Ask ${api.owner}.`}
    </p>
  );
}

function Example({ path }: { path: string }) {
  const [language, setLanguage] = useState<keyof typeof calls>('Address');
  const [place = '', question = ''] = path.split('?');
  const pairs = [...new URLSearchParams(question)];
  const calls = {
    Address: `${HOME}${path}`,
    Python: `import requests\n\nanswer = requests.get(\n    "${HOME}${place}",\n    params={\n${pairs.map(([key, value]) => `        "${key}": "${value}",`).join('\n')}\n    },\n    timeout=60,\n)\nanswer.raise_for_status()\nrows = answer.json()["rows"]`,
    JavaScript: `const answer = await fetch(\n  '${HOME}${path}',\n);\nif (!answer.ok) throw new Error((await answer.json()).error);\nconst { rows } = await answer.json();`,
  };
  return (
    <section>
      <h2>Ask it</h2>
      <p>
        Start the API with <code>make -C api serve</code>. This example works as it is, from a program and not
        from a web page.
      </p>
      <fieldset className="tabs">
        <legend className="sr">Language of the example</legend>
        {(Object.keys(calls) as (keyof typeof calls)[]).map((item) => (
          <button key={item} type="button" aria-pressed={language === item} onClick={() => setLanguage(item)}>
            {item}
          </button>
        ))}
      </fieldset>
      <Code>{calls[language]}</Code>
    </section>
  );
}

function Version({ version, table }: { version: ApiVersion; table: Table | undefined }) {
  const titleOf = (name: string) => table?.columns.find((column) => column.name === name)?.title ?? name;
  return (
    <section>
      <h2>Version {version.version}</h2>
      {version.lastDay && (
        <p>
          {version.ended
            ? `It ended on ${showDay(version.lastDay)}.`
            : `Its last day is ${showDay(version.lastDay)}. Until then it answers as before.`}
        </p>
      )}
      {!version.ended && (
        <>
          <table className="stack">
            <thead>
              <tr>
                <th>Number</th>
                <th>What it means</th>
              </tr>
            </thead>
            <tbody>
              {version.numbers.map((number) => (
                <tr key={number.name}>
                  <td data-l="Number">
                    <strong>{number.title}</strong> <code>{number.name}</code>
                  </td>
                  <td data-l="What it means">{number.meaning || '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>
            Can be split by, and limited to one value of:{' '}
            {version.splitBy.map((name, index) => (
              <span key={name}>
                {index > 0 && ', '}
                {titleOf(name)} <code>{name}</code>
              </span>
            ))}
            .
          </p>
        </>
      )}
    </section>
  );
}
