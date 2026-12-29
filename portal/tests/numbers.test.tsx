// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { Table } from '../src/types';
import { SharedNumbers } from '../src/ui/Numbers';

const TABLE: Table = {
  id: 'gold-shop-parcels',
  name: 'parcels',
  title: 'Parcels',
  layer: 'gold',
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'Parcels per carrier',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [{ name: 'carrier', title: 'Who carries it', type: 'text', meaning: '', from: [] }],
  inputs: [],
};
const NUMBER = {
  name: 'on_time_share',
  title: 'Share on time',
  meaning: 'The share that arrived in time.',
  unit: 'share',
  owner: 'sales-team',
  splitBy: ['carrier', 'gone'],
  file: 'analytics/metrics/shop/on_time_share.yaml',
  rule: { title: 'Parcels', text: ['Late is not on time.'], file: 'docs/business-rules.md' },
};

afterEach(cleanup);
const shown = (table: Partial<Table>) =>
  render(<SharedNumbers table={{ ...TABLE, ...table }} />).container.textContent ?? '';

it('says what each number means, its unit, its owner, its columns and its rule', () => {
  const text = shown({ numbers: [NUMBER] });
  expect(screen.getByRole('heading', { level: 3 }).textContent).toBe('Share on time');
  for (const part of [
    'The share that arrived in time.',
    'A share, shown as a percentage',
    'sales-team',
    'Who carries it, gone',
    'Late is not on time.',
    'docs/business-rules.md',
  ])
    expect(text).toContain(part);
  expect(text).not.toContain('could not be read');
});

it('says when a number may be missing, also when no other is there', () => {
  expect(shown({ numbersUnread: true })).toContain('one may be missing here');
  cleanup();
  const both = shown({ numbers: [NUMBER], numbersUnread: true });
  expect(both).toContain('one may be missing here');
  expect(both).toContain('Share on time');
});

it('shows nothing for a table without such numbers', () => {
  expect(shown({})).toBe('');
});
