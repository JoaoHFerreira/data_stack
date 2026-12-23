import type { Place } from '../lib/request';
import { usePortal } from '../state';
import { SelectField } from './parts';

/** The only one there is, or what the person chose. A name that is gone counts as no choice. */
const oneOf = (known: string[], chosen: string) =>
  known.length === 1 ? (known[0] ?? '') : known.includes(chosen) ? chosen : '';

/** The team and the domain of a new table, from the ones that the platform has. */
export function usePlace(chosen: Omit<Place, 'name'>): Omit<Place, 'name'> & { problem: string } {
  const { catalog } = usePortal();
  const owner = oneOf(catalog?.owners ?? [], chosen.owner);
  const domain = oneOf(catalog?.domains ?? [], chosen.domain);
  const problem =
    (!domain && 'Choose the domain that this table belongs to.') ||
    (!owner && 'Choose the team that owns this data.') ||
    '';
  return { owner, domain, problem };
}

export function PlaceFields({
  owner,
  domain,
  onChange,
}: Omit<Place, 'name'> & { onChange: (part: Partial<Place>) => void }) {
  const { catalog } = usePortal();
  return (
    <>
      <SelectField
        label="Which domain is it part of?"
        value={domain}
        options={catalog?.domains ?? []}
        empty={domain ? undefined : 'Choose a domain'}
        onChange={(value) => onChange({ domain: value })}
        hint="A domain is a part of the company with its own data."
      />
      <SelectField
        label="Who owns it?"
        value={owner}
        options={catalog?.owners ?? []}
        empty={owner ? undefined : 'Choose a team'}
        onChange={(value) => onChange({ owner: value })}
        hint="They answer questions about it."
      />
    </>
  );
}
