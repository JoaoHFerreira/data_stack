// @vitest-environment jsdom
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';

const user = userEvent.setup();

async function open(route: string) {
  await act(async () => {
    location.hash = route;
    dispatchEvent(new HashChangeEvent('hashchange'));
  });
}
const start = () =>
  render(
    <PortalProvider>
      <App />
    </PortalProvider>,
  );
const press = (name: string | RegExp) => user.click(screen.getByRole('button', { name }));
const choose = (label: string | RegExp, option: string) =>
  user.selectOptions(screen.getByLabelText(label), option);
const write = async (label: string | RegExp, text: string) => {
  await user.clear(screen.getByLabelText(label));
  await user.type(screen.getByLabelText(label), text);
};
/** The person plays the reviewer until the newest request is ready. */
async function approve() {
  for (let step = 0; step < 3; step += 1)
    await user.click(screen.getAllByRole('button', { name: /^Preview: move to/ })[0] as HTMLElement);
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(cleanup);

describe('a business user', () => {
  it('searches with their own words and finds the answer', async () => {
    await open('home');
    start();
    await user.type(screen.getByLabelText('Search the data'), 'late');
    await press('Search');
    await open('data');
    expect(screen.getByRole('link', { name: 'Delivery performance' })).toBeTruthy();
  });

  it('gets the rows behind a number, and the numbers agree', async () => {
    await open('table-gold-daily-sales');
    start();
    await user.click(screen.getAllByRole('button', { name: 'Explain' })[2] as HTMLElement);
    const box = screen.getByText(/Made from/).closest('div') as HTMLElement;
    const said = Number(
      /Total order value: €([\d,.]+)\. Number/.exec(box.textContent ?? '')?.[1]?.replace(',', ''),
    );
    const cells = [...box.querySelectorAll('tbody tr td:last-child')].map((cell) =>
      Number(cell.textContent?.replace(/[€,]/g, '')),
    );
    expect(cells.length).toBeGreaterThan(0);
    expect(cells.reduce((a, b) => a + b, 0)).toBeCloseTo(said, 2);
  });

  it('is warned when an earlier table is late', async () => {
    await open('table-gold-delivery-performance');
    start();
    expect(screen.getByText(/Be careful with these numbers/).textContent).toContain('Shipments is late');
  });

  it('asks for access, and sees names only after it is given', async () => {
    await open('table-silver-customers');
    start();
    expect(screen.queryByText('ana1@example.com')).toBeNull();
    await press('Ask Customer team');
    expect(screen.getByRole('alert').textContent).toContain('Write why');
    await write('Why do you need it?', 'Send the winter letter');
    await press('Ask Customer team');
    await open('requests');
    await approve();
    await open('table-silver-customers');
    expect(screen.getByText('ana1@example.com')).toBeTruthy();
  });
});

describe('gold table', () => {
  it('goes from a question to a table, its lineage and an API', async () => {
    await open('create-gold');
    start();
    await press('Next');
    expect(screen.getByRole('alert').textContent).toBe('Choose what to count.');
    await choose('What is your question about?', 'Order lines');
    await user.click(screen.getByLabelText('Total line value'));
    await press('Next');
    await choose('Add a split', 'Segment (Customers)');
    await choose('Add a filter', 'Order status (Orders)');
    await choose('Order status: compare', 'is not');
    await choose('Order status: value', 'cancelled');
    expect(screen.queryByRole('option', { name: /Email/ })).toBeNull();
    await press('Next');
    await write('Name', 'Daily sales');
    await write(/What do the numbers mean/, 'Sales by kind of customer');
    await press('Next');
    expect(screen.getByRole('alert').textContent).toContain('already a table called Daily sales');
    await write('Name', 'Sales per segment');
    await press('Next');
    await press('Send for approval');
    await open('requests');
    expect(screen.getByText('Gold table: Sales per segment')).toBeTruthy();
    await approve();

    await open('table-gold-sales-per-segment');
    expect(screen.getAllByText(/Loyal/).length).toBeGreaterThan(0);
    expect(screen.getByText(/where order status is not cancelled|Read it with SQL/)).toBeTruthy();
    await open('lineage-gold-sales-per-segment');
    const pressed = screen.getAllByRole('button', { pressed: true });
    expect(pressed[0]?.textContent).toContain('Sales per segment');
    await open('create-api-gold-sales-per-segment');
    expect(screen.getByText(/"total_line_value"/)).toBeTruthy();
  });

  it('lets the person change the table after coming from a link', async () => {
    await open('create-gold-silver-orders');
    start();
    await choose('What is your question about?', 'Refunds');
    await open('create-gold-silver-refunds');
    expect(location.hash).toBe('#create-gold-silver-refunds');
    expect(screen.getByLabelText('Total refund value')).toBeTruthy();
  });

  it('keeps the work when the page is reloaded', async () => {
    await open('create-gold-silver-refunds');
    const page = start();
    await user.click(screen.getByLabelText('Total refund value'));
    page.unmount();
    start();
    expect((screen.getByLabelText('Total refund value') as HTMLInputElement).checked).toBe(true);
  });
});

describe('pipeline', () => {
  it('brings a company table in and sets bad rows aside', async () => {
    await open('create-pipeline-source-tickets');
    start();
    await press('Next');
    await press('Next');
    expect(screen.getByText('2 rows set aside now')).toBeTruthy();
    await press('Next');
    await press('Next');
    await press('Send for approval');
    await open('requests');
    await approve();
    await open('create-gold');
    expect(screen.getByRole('option', { name: 'Support tickets' })).toBeTruthy();
  });

  it('reads a file and does not go on before personal data is decided', async () => {
    await open('create-pipeline');
    start();
    const text = 'Store,Manager email,Target value\n1,ana@example.com,500\n2,bo@example.com,700\n';
    const file = new File([text], 'Store targets.csv', { type: 'text/csv' });
    await user.upload(screen.getByLabelText(/choose a CSV file/), file);
    expect(await screen.findByText('Store targets: 2 rows')).toBeTruthy();
    expect(screen.queryByText('ana@example.com')).toBeNull();
    await press('Next');
    await press('Next');
    expect(screen.getByRole('alert').textContent).toContain('Manager email');
    await choose('Manager email', 'mask');
    await press('Next');
    await press('Next');
    await choose('Who owns it?', 'Sales team');
    await write(/one row mean/, 'The target of one store');
    await press('Next');
    await press('Send for approval');
    await open('requests');
    await approve();
    await open('table-silver-store-targets');
    expect(screen.getByText('a•••@example.com')).toBeTruthy();
    expect(screen.queryByText(/Ask for access/)).toBeNull();
  });

  it('explains a file that it cannot read', async () => {
    await open('create-pipeline');
    start();
    await user.upload(
      screen.getByLabelText(/choose a CSV file/),
      new File(['a,b\n1'], 'a.csv', { type: 'text/csv' }),
    );
    expect((await screen.findByRole('alert')).textContent).toContain('Row 2 has 1 values');
  });
});

describe('data API', () => {
  it('shows the real answer for a filter, and never offers personal fields', async () => {
    await open('create-api-silver-customers');
    start();
    expect(screen.queryByLabelText('Email')).toBeNull();
    expect(screen.getByText(/3 personal columns cannot be given/)).toBeTruthy();
    await press('Next');
    await user.click(screen.getByLabelText('Segment'));
    await choose('Try segment', 'Loyal');
    const [call, answer] = [...document.querySelectorAll('aside pre')].map((item) => item.textContent ?? '');
    expect(call).toContain('segment=Loyal');
    const { rows } = JSON.parse(answer ?? '');
    expect(rows.length).toBeGreaterThan(0);
    expect(rows.every((row: { segment: string }) => row.segment === 'Loyal')).toBe(true);
  });
});

describe('missing data and lineage', () => {
  it('shows what we have while somebody asks for more', async () => {
    await open('create-table');
    start();
    await write('What data do you need?', 'refunds');
    expect(
      within(screen.getByLabelText('What we already have')).getAllByRole('link', { name: 'Refunds' }).length,
    ).toBeGreaterThan(0);
    await press('Send request');
    expect(screen.getByRole('alert').textContent).toContain('what you will do with it');
  });

  it('follows one column to its system and to the app that uses it', async () => {
    await open('lineage-silver-orders');
    start();
    await choose('Column', 'Order value');
    const text = screen.getByText(/Starts in/).textContent;
    expect(text).toContain('Orders (total), Online shop');
    expect(text).toContain('Daily sales for the finance app (total_order_value)');
  });

  it('cancels a request only after a second press, and its tables disappear', async () => {
    await open('requests');
    start();
    await user.click(screen.getAllByRole('button', { name: 'Cancel request' })[0] as HTMLElement);
    await press('Yes, cancel this request');
    expect(screen.queryByText('Pipeline for Campaigns')).toBeNull();
    await open('table-silver-campaigns');
    expect(screen.getByText(/This table does not exist/)).toBeTruthy();
  });
});
