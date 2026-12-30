import { type ReactNode, useCallback, useEffect, useState } from 'react';
import { askServer } from '../connection';
import type { Person } from '../types';
import { SelectField } from '../ui/parts';

/** One role of one person. `taken_at`: it has ended, and stays in the list. */
interface Grant {
  grant: number;
  number: number;
  id: string;
  name: string;
  left_at: string | null;
  role: string;
  domain: string;
  granted_by: string | null;
  /** Names can be the same, and change. */
  granted_by_id: string | null;
  granted_at: string;
  taken_by: string | null;
  taken_by_id: string | null;
  taken_at: string | null;
}
interface Waiting {
  number: number;
  id: string;
  name: string;
  first_seen: string;
}
interface Lists {
  roles: Grant[];
  domains: string[];
  people: Waiting[];
}
const ROLES = [
  { value: 'reader', label: 'Reader: sees tables and numbers' },
  { value: 'builder', label: 'Builder: also sends requests' },
  { value: 'approver', label: 'Approver: also answers who may see a closed table' },
  { value: 'admin', label: 'Admin: gives and takes roles' },
] as const;
type RoleName = (typeof ROLES)[number]['value'];

const inDomain = (domain: string) => (domain === '*' ? 'all domains' : domain);
const day = (time: string) => time.slice(0, 10);
const isAdmin = ({ roles }: Person) => roles?.some(({ role }) => role === 'admin') ?? false;

/** Whether somebody can send a request. */
export const isBuilder = ({ roles }: Person) => roles?.some(({ role }) => role === 'builder') ?? false;

/** Who may do what. The page only shows it: the server checks each question itself. */
export function People({ person, changed }: { person: Person | null; changed: () => void }) {
  return (
    <div className="page people">
      <div className="head">
        <h1>People and roles</h1>
        <p>
          Roles decide who sees which tables, and who can do what. A name stays here until the owner has
          decided how long.
        </p>
      </div>
      {person ? (
        <>
          <Mine person={person} />
          {isAdmin(person) && <Everybody changed={changed} />}
        </>
      ) : (
        <p>Sign in to see your roles.</p>
      )}
    </div>
  );
}

function Mine({ person }: { person: Person }) {
  return (
    <section>
      <h2>My roles</h2>
      <p>
        {person.name}, with the id <code>{person.id}</code>
      </p>
      {person.roles?.length ? (
        <ul>
          {person.roles.map(({ role, domain }) => (
            <li key={`${role} ${domain}`}>
              {role} in {inDomain(domain)}
            </li>
          ))}
        </ul>
      ) : (
        <p>You have no role yet. An admin can give you one: tell them your id.</p>
      )}
    </section>
  );
}

function Everybody({ changed }: { changed: () => void }) {
  const [lists, setLists] = useState<Lists | null>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const read = useCallback(async () => {
    const [{ roles, domains }, { people }] = await Promise.all([
      askServer<Omit<Lists, 'people'>>('api/people/roles'),
      askServer<Pick<Lists, 'people'>>('api/people/without_role'),
    ]);
    setLists({ roles, domains, people });
  }, []);
  useEffect(() => {
    read().catch((error: Error) => setProblem(error.message));
  }, [read]);
  const send = async (path: string, body: object) => {
    setBusy(true);
    setProblem('');
    try {
      await askServer(`api/people/${path}`, JSON.stringify(body));
      await read();
    } catch (error) {
      setProblem((error as Error).message);
    }
    setBusy(false);
    // The own roles can be other ones now.
    changed();
  };
  const alert = problem && (
    <p className="notice warn" role="alert">
      {problem}
    </p>
  );
  if (!lists) return alert || <p>Reading the roles…</p>;
  const take = (one: Grant) =>
    confirm(`Take the role ${one.role} in ${inDomain(one.domain)} from ${one.name} (${one.id})?`) &&
    send('take', { grant: one.grant });
  const left = ({ number, name, id }: Pick<Waiting, 'number' | 'name' | 'id'>) =>
    confirm(`Did ${name} (${id}) leave? All their roles end, and they cannot sign in any more.`) &&
    send('left', { person: number });
  const open = lists.roles.filter((one) => !one.taken_at);
  const ended = lists.roles.filter((one) => one.taken_at);
  return (
    <>
      {alert}
      <fieldset disabled={busy}>
        <GiveRole lists={lists} send={(body) => send('give', body)} />
        <List
          title="Signed in, and without a role"
          empty="Everybody has a role."
          head={['Name', 'Id', 'First seen']}
          rows={lists.people.map((one) => [
            one.number,
            one.name,
            <code key="id">{one.id}</code>,
            day(one.first_seen),
            <LeftButton key="left" onClick={() => left(one)} />,
          ])}
        />
        <List
          title="Roles"
          empty="Nobody has a role."
          head={['Name', 'Id', 'Role', 'In', 'Given']}
          rows={open.map((one) => [
            one.grant,
            one.left_at ? `${one.name} (left)` : one.name,
            <code key="id">{one.id}</code>,
            one.role,
            inDomain(one.domain),
            given(one),
            <span key="do" className="buttons">
              <button type="button" className="link" onClick={() => take(one)}>
                Take away
              </button>
              {!one.left_at && <LeftButton onClick={() => left(one)} />}
            </span>,
          ])}
        />
        <List
          title="Roles that ended"
          empty="None yet."
          head={['Name', 'Id', 'Role', 'In', 'Given', 'Ended']}
          rows={ended.map((one) => [
            one.grant,
            one.left_at ? `${one.name} (left)` : one.name,
            <code key="id">{one.id}</code>,
            one.role,
            inDomain(one.domain),
            given(one),
            `${day(one.taken_at ?? '')} by ${one.taken_by} (${one.taken_by_id})`,
          ])}
        />
      </fieldset>
    </>
  );
}

const given = (one: Grant) =>
  `${day(one.granted_at)} by ${one.granted_by ? `${one.granted_by} (${one.granted_by_id})` : 'the settings of the portal'}`;

const LeftButton = ({ onClick }: { onClick: () => void }) => (
  <button type="button" className="link" onClick={onClick}>
    Has left
  </button>
);

function GiveRole({ lists, send }: { lists: Lists; send: (body: object) => void }) {
  const [person, setPerson] = useState('');
  const [role, setRole] = useState<RoleName>('reader');
  const [domain, setDomain] = useState('');
  const people = new Map(
    [...lists.people, ...lists.roles.filter((one) => !one.left_at)].map(({ number, name, id }) => [
      String(number),
      `${name} (${id})`,
    ]),
  );
  // An admin is always admin of all domains.
  const place = role === 'admin' ? '*' : domain;
  return (
    <section>
      <h2>Give a role</h2>
      <SelectField
        label="Person"
        value={people.has(person) ? person : ''}
        options={[...people].map(([value, label]) => ({ value, label }))}
        onChange={setPerson}
        empty="Choose somebody"
        hint="Somebody new is here after signing in once. Two people can have the same name: compare the id."
      />
      <SelectField label="Role" value={role} options={ROLES} onChange={setRole} />
      <SelectField
        label="In"
        value={place}
        options={(role === 'admin' ? ['*'] : lists.domains).map((value) => ({
          value,
          label: inDomain(value),
        }))}
        onChange={setDomain}
        empty={role === 'admin' ? undefined : 'Choose a domain'}
      />
      <button
        type="button"
        className="main"
        disabled={!people.has(person) || !place}
        onClick={() => send({ person: Number(person), role, domain: place })}
      >
        Give this role
      </button>
    </section>
  );
}

function List({
  title,
  empty,
  head,
  rows,
}: {
  title: string;
  empty: string;
  head: string[];
  /** The first of each is its key. One more than `head` is a column of buttons. */
  rows: [key: number, ...cells: ReactNode[]][];
}) {
  return (
    <section>
      <h2>{title}</h2>
      {rows.length ? (
        <div className="scroll">
          <table aria-label={title}>
            <thead>
              <tr>
                {head.map((name) => (
                  <th key={name}>{name}</th>
                ))}
                {(rows[0]?.length ?? 0) > head.length + 1 && <th>Change</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map(([key, ...cells]) => (
                <tr key={key}>
                  {cells.map((cell, index) => (
                    <td key={head[index] ?? 'change'}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="quiet">{empty}</p>
      )}
    </section>
  );
}
