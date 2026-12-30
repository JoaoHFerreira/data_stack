import { useState } from 'react';
import { searchTables } from '../lib/search';
import { TEAMS } from '../samples/catalog';
import { usePortal } from '../state';
import { LAYERS } from '../ui/format';
import { SelectField, TextField } from '../ui/parts';

const CHOICES = [
  [
    'create-pipeline',
    'silver',
    'Bring data in',
    'You know the table or have a file. Get a clean copy that stays up to date.',
    'Pipeline',
  ],
  [
    'create-gold',
    'gold',
    'Combine tables',
    'You have a question. Choose the numbers and how to split them.',
    'Gold table',
  ],
  [
    'create-api',
    'api',
    'Give data to an app',
    'A program needs the data. Choose exactly what it can ask.',
    'Data API',
  ],
  [
    'create-table',
    'source',
    'Ask for missing data',
    'You cannot find it. Say what you need and we look for it.',
    'Request',
  ],
] as const;

/** What a tool that receives requests can build. The others go to the sample, also next to the real tables. */
const REAL = ['create-pipeline', 'create-gold', 'create-api'];

export function Create() {
  const { catalog } = usePortal();
  return (
    <div className="page">
      <header className="head">
        <h1>Create</h1>
        <p>Nothing goes live before the owner of the data agrees. You can try freely.</p>
      </header>
      <div className="choices">
        {CHOICES.map(([route, color, title, text, name]) => (
          <a key={route} href={`#${route}`} className={color}>
            <small>{name}</small>
            <strong>{title}</strong>
            <span>{text}</span>
            {catalog && !REAL.includes(route) && <span>Sample only: nobody receives it yet.</span>}
          </a>
        ))}
      </div>
    </div>
  );
}

const PLACES = [
  'I do not know',
  'A database of the company',
  'An online tool, such as a CRM or a shop',
  'A spreadsheet that somebody keeps',
  'Outside the company, public or bought',
] as const;

export function RequestTable() {
  const { tables, send, terms } = usePortal();
  const [what, setWhat] = useState('');
  const [where, setWhere] = useState<(typeof PLACES)[number]>(PLACES[0]);
  const [system, setSystem] = useState('');
  const [why, setWhy] = useState('');
  const [team, setTeam] = useState('');
  const [tried, setTried] = useState(false);
  const known = what.trim().length > 2 ? searchTables([...tables.values()], what, terms).slice(0, 4) : [];
  const problem = !what.trim()
    ? 'Say what data you need.'
    : !why.trim()
      ? 'Say what you will do with it. It decides what we build first.'
      : !team
        ? 'Choose your team, so that we know who to ask.'
        : '';
  const submit = () => {
    if (problem) {
      setTried(true);
      return;
    }
    const place = system.trim() ? `${where} (${system.trim()})` : where;
    send({
      kind: 'table',
      title: `Table: ${what.trim()}`,
      detail: [`Where it lives: ${place}`, `Why: ${why.trim()}`, `Asked by: ${team}`],
      checks: [
        { text: 'It says why it is needed', ok: true },
        { text: 'Somebody knows where it lives', ok: where !== PLACES[0] },
      ],
    });
  };
  return (
    <div className="page">
      <header className="head">
        <h1>Ask for missing data</h1>
        <p>Use your own words. Somebody from the data team looks for the source.</p>
      </header>
      <div className="split">
        <section>
          <TextField
            label="What data do you need?"
            value={what}
            onChange={setWhat}
            placeholder="For example: visits to our website, per day"
          />
          <SelectField label="Where does it live?" value={where} options={PLACES} onChange={setWhere} />
          {where !== PLACES[0] && (
            <TextField
              label="Its name, if you know it"
              value={system}
              onChange={setSystem}
              hint="Never write a password here. Access is arranged with the owner of the system."
            />
          )}
          <TextField label="What will you do with it?" value={why} onChange={setWhy} long />
          <SelectField
            label="Your team"
            value={team}
            options={TEAMS}
            onChange={setTeam}
            empty="Choose a team"
          />
          {tried && problem && (
            <p className="problem" role="alert">
              {problem}
            </p>
          )}
          <button type="button" className="main" onClick={submit}>
            Send request
          </button>
        </section>
        <aside aria-label="What we already have">
          <h2>We may have it already</h2>
          {known.length === 0 && <p>Matches appear here while you write.</p>}
          <ul className="rows">
            {known.map((table) => (
              <li key={table.id}>
                <a href={`#table-${table.id}`}>{table.title}</a>
                <span>{LAYERS[table.layer].short}</span>
                <small>{table.meaning}</small>
              </li>
            ))}
          </ul>
          <p>
            Is it a file on your computer? <a href="#create-pipeline">Bring the file in yourself</a>
          </p>
        </aside>
      </div>
    </div>
  );
}
