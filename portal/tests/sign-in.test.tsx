// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Kind } from '../src/types';
import { tools } from './tools';

const ANA = { person: { name: 'Ana Example' } };
const NOBODY = { person: null };
const user = userEvent.setup();
let asked: string[];
let me: object;

async function open(kinds: Kind[] = ['sign_in'], catalog = true) {
  const content: Catalog = {
    connections: tools(kinds),
    owners: [],
    domains: [],
    version: null,
    tables: [],
    terms: [],
    problems: [],
  };
  await act(async () => {
    render(
      <PortalProvider catalog={catalog ? content : undefined}>
        <App />
      </PortalProvider>,
    );
  });
}
const text = () => document.body.textContent ?? '';

beforeEach(() => {
  asked = [];
  me = NOBODY;
  location.hash = 'help';
  localStorage.clear();
  vi.stubGlobal('scrollTo', () => {});
  vi.stubGlobal('fetch', async (path: string, options?: RequestInit) => {
    asked.push(`${options?.method ?? 'GET'} ${path}`);
    if (path === 'api/sign_in/end') me = NOBODY;
    return new Response(JSON.stringify(me));
  });
});
afterEach(cleanup);

it('offers to sign in, and does not say that this protects something', async () => {
  await open();
  expect(screen.getByRole('link', { name: 'Sign in' }).getAttribute('href')).toBe('api/sign_in/start');
  expect(text()).toContain('It does not protect anything yet.');
  expect(screen.getByLabelText('I am a'), 'still a free choice').toBeTruthy();
});

it('shows who is there, and signs out on the server', async () => {
  me = ANA;
  await open();
  expect(text()).toContain('Ana Example');
  expect(text()).toContain('It does not protect anything yet.');
  expect(text()).toContain('does not sign you out where you signed in');
  await user.click(screen.getByRole('button', { name: 'Sign out' }));
  await waitFor(() => expect(text()).not.toContain('Ana Example'));
  expect(asked).toEqual(['GET api/sign_in/me', 'POST api/sign_in/end']);
  expect(screen.getByRole('link', { name: 'Sign in' })).toBeTruthy();
});

it('says why signing in did not work', async () => {
  me = { ...NOBODY, problem: 'This sign-in is too old.' };
  await open();
  expect(screen.getByRole('alert').textContent).toBe('This sign-in is too old.');
  expect(screen.getByRole('link', { name: 'Sign in' })).toBeTruthy();
});

it('says nothing about signing in when it is not connected, or in the sample', async () => {
  await open([]);
  expect(text()).not.toMatch(/sign in|signing in/i);
  cleanup();
  await open([], false);
  expect(text()).not.toMatch(/sign in|signing in/i);
  expect(asked).toEqual([]);
});
