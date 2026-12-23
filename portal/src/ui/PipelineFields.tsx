import { ruleText, sameRule } from '../lib/pipeline';
import type { SourceTable } from '../samples/sources';
import { REFRESHES, type Refresh, type Rule, type Table } from '../types';
import { SelectField, Tick } from './parts';

/** What we know without a look at the rows: which columns arrive, and as what. */
export const ColumnsPreview = ({
  source,
  clean,
  open,
}: {
  source: SourceTable;
  clean: Pick<Table, 'columns'>;
  open: string[];
}) => (
  <>
    <ol className="mini">
      <li className="source">{source.system}</li>
      <li className="bronze">Raw copy</li>
      <li className="silver">Clean</li>
    </ol>
    <ul className="summary">
      {clean.columns.map((column) => (
        <li key={column.name}>
          <code>{column.name}</code> <small>{column.stored}</small>{' '}
          {open.includes(column.name) && <span className="lock">Sounds personal: you decide</span>}
          {column.personal && (
            <span className="lock">{column.masked ? 'Personal, masked' : 'Personal, readable'}</span>
          )}
        </li>
      ))}
    </ul>
    <p className="quiet">The portal reads only the names of a database, so there are no rows to show.</p>
  </>
);

interface RuleProps {
  suggested: Rule[];
  off: Rule[];
  onChange: (off: Rule[]) => void;
  titleOf: (column: string) => string;
  /** What to say about a rule that is on. */
  noteOf: (rule: Rule) => string;
}
/** The rules that fit the columns. A person only switches them on or off. */
export const RuleTicks = ({ suggested, off, onChange, titleOf, noteOf }: RuleProps) =>
  suggested.map((rule) => {
    const on = !off.some((item) => sameRule(item, rule));
    return (
      <Tick
        key={`${rule.kind} ${rule.column}`}
        checked={on}
        onChange={(now) => onChange(now ? off.filter((item) => !sameRule(item, rule)) : [...off, rule])}
        note={on ? noteOf(rule) : 'Off'}
      >
        {ruleText(rule, titleOf)}
      </Tick>
    );
  });

interface WhenProps<T extends Refresh> {
  refresh: T;
  readyBy: string;
  onChange: (part: { refresh?: Exclude<Refresh, 'Once'>; readyBy?: string }) => void;
}
export const WhenFields = <T extends Refresh>({ refresh, readyBy, onChange }: WhenProps<T>) => (
  <>
    <SelectField<Exclude<Refresh, 'Once'>>
      label="How often do you need new data?"
      value={refresh === 'Once' ? '' : refresh}
      options={REFRESHES}
      onChange={(value) => onChange({ refresh: value })}
      hint="Most reports need it once a day. More often costs more."
    />
    {refresh === 'Every day' && (
      <SelectField
        label="Ready at (UTC)"
        value={readyBy}
        options={['05:00', '06:00', '07:00', '08:00', '12:00']}
        onChange={(value) => onChange({ readyBy: value })}
      />
    )}
  </>
);
