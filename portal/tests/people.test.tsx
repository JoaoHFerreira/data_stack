// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Person } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const BO: Person = { number: 1, id: 'bo-1', name: 'Bo Example', roles: [{ role: 'admin', domain: '*' }] };
const ANA: Person = { number: 2, id: 'ana-2', name: 'Ana Example', roles: [] };
const grant = (more: object) => ({
  grant: 1,
  number: 1,
  id: 'bo-1',
  name: 'Bo Example',
  left_at: null,
  role: 'admin',
  domain: '*',
  granted_by: null,
  granted_by_id: null,
  granted_at: '2026-12-30T10:00:00Z',
  taken_by: null,
  taken_by_id: null,
  taken_at: null,
  ...more,
});
const ENDED = {
  grant: 2,
  number: 3,
  id: 'cy-3',
  name: 'Cy Example',
  role: 'reader',
  domain: 'shop',
  granted_by: 'Bo Example',
  granted_by_id: 'bo-7',
  left_at: '2026-12-31T10:00:00Z',
  taken_by: 'Bo Example',
  taken_by_id: 'bo-1',
  taken_at: '2026-12-31T10:00:00Z',
};
let asked: string[];
let me: Person | null;
let answer: () => Response;

async function open(hash = 'people') {
  location.hash = hash;
  const content: Catalog = {
    connections: tools(['sign_in', 'people']),
    owners: [],
    domains: [],
    version: null,
    tables: [],
    terms: [],
    problems: [],
  };
  await act(async () => {
    render(
      <PortalProvider catalog={content}>
        <App />
      </PortalProvider>,
    );
  });
}
const text = () => document.body.textContent ?? '';
const json = (content: object, status = 200) => new Response(JSON.stringify(content), { status });
const table = (name: string) => within(screen.getByRole('table', { name }));

beforeEach(() => {
  asked = [];
  me = BO;
  answer = () => json({ done: true });
  localStorage.clear();
  vi.stubGlobal('scrollTo', () => {});
  vi.stubGlobal('confirm', () => true);
  vi.stubGlobal('fetch', async (path: string, options?: RequestInit) => {
    if (options?.method === 'POST') {
      asked.push(`${path} ${options.body}`);
      return answer();
    }
    if (path === 'api/people/roles') {
      return json({ roles: [grant({}), grant(ENDED)], domains: ['*', 'shop'] });
    }
    if (path === 'api/people/without_role') {
      return json({ people: [{ ...ANA, roles: undefined, first_seen: '2026-12-30T11:00:00Z' }] });
    }
    return json({ person: me });
  });
});
afterEach(cleanup);

it('says what is kept before somebody signs in, and that roles protect little yet', async () => {
  me = null;
  await open('help');
  expect(text()).toContain('The portal keeps your id and your name.');
  expect(text()).toContain('Roles are not checked everywhere yet');
  cleanup();
  await open();
  expect(text()).toContain('Sign in to see your roles.');
});

it('shows somebody without a role their name and id, and nobody else', async () => {
  me = ANA;
  await open();
  expect(screen.getByRole('link', { name: 'Ana Example' }).getAttribute('href')).toBe('#people');
  expect(text()).toContain('You have no role yet.');
  expect(text()).toContain('ana-2');
  expect(text()).toContain('A name stays here until the owner has decided how long.');
  expect(text()).not.toContain('Give a role');
  expect(text()).not.toContain('Bo Example');
});

it('shows an admin who has a role, who waits for one, and which ones ended', async () => {
  await open();
  await screen.findByText('Give a role');
  expect(table('Roles').getAllByRole('row')).toHaveLength(2);
  expect(table('Roles').getByText('2026-12-30 by the settings of the portal')).toBeTruthy();
  expect(table('Signed in, and without a role').getByText('ana-2')).toBeTruthy();
  const ended = table('Roles that ended');
  expect(ended.getByText('Cy Example (left)')).toBeTruthy();
  expect(ended.getByText('2026-12-30 by Bo Example (bo-7)')).toBeTruthy();
  expect(ended.getByText('2026-12-31 by Bo Example (bo-1)')).toBeTruthy();
  expect(ended.queryByRole('button')).toBeNull();
});

it('gives a role, and an admin is always admin of all domains', async () => {
  await open();
  const button = () => screen.getByRole<HTMLButtonElement>('button', { name: 'Give this role' });
  await user.selectOptions(await screen.findByLabelText('Person'), 'Ana Example (ana-2)');
  expect(button().disabled).toBe(true);
  expect(screen.queryByRole('option', { name: /Cy Example/ }), 'who left gets no role').toBeNull();
  await user.selectOptions(screen.getByLabelText('In'), 'shop');
  await user.click(button());
  await waitFor(() => expect(button().matches(':disabled')).toBe(false));
  await user.selectOptions(screen.getByLabelText('Role'), 'admin');
  expect(screen.getByLabelText<HTMLSelectElement>('In').value).toBe('*');
  await user.click(button());
  await waitFor(() =>
    expect(asked).toEqual([
      'api/people/give {"person":2,"role":"reader","domain":"shop"}',
      'api/people/give {"person":2,"role":"admin","domain":"*"}',
    ]),
  );
});

it('asks before it takes a role away or says that somebody left', async () => {
  const questions: string[] = [];
  let yes = false;
  vi.stubGlobal('confirm', (question: string) => questions.push(question) && yes);
  await open();
  const waiting = () => table('Signed in, and without a role');
  await screen.findByText('Give a role');
  await user.click(table('Roles').getByRole('button', { name: 'Take away' }));
  await user.click(waiting().getByRole('button', { name: 'Has left' }));
  expect(asked).toEqual([]);
  expect(questions).toEqual([
    'Take the role admin in all domains from Bo Example (bo-1)?',
    'Did Ana Example (ana-2) leave? All their roles end, and they cannot sign in any more.',
  ]);
  yes = true;
  await user.click(waiting().getByRole('button', { name: 'Has left' }));
  await waitFor(() => expect(asked).toEqual(['api/people/left {"person":2}']));
});

it('shows why the server refused', async () => {
  answer = () => json({ error: 'This is the last admin. Make somebody else admin first.' }, 422);
  await open();
  await screen.findByText('Give a role');
  await user.click(table('Roles').getByRole('button', { name: 'Take away' }));
  expect((await screen.findByRole('alert')).textContent).toContain('This is the last admin.');
  expect(table('Roles').getByText('Bo Example'), 'the list stays').toBeTruthy();
});

it('hides the lists when the own admin role is gone', async () => {
  await open();
  await screen.findByText('Give a role');
  me = { ...BO, roles: [] };
  await user.click(table('Roles').getByRole('button', { name: 'Take away' }));
  await waitFor(() => expect(text()).toContain('You have no role yet.'));
  expect(text()).not.toContain('Give a role');
});
