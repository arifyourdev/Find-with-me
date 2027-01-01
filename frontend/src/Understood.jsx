import { useState } from 'react';
import PlacePicker from './PlacePicker.jsx';

const ALL = { id: 'all', label: 'All types' };
const isAll = (type) => type?.id === ALL.id;
const byLabel = (a, b) => isAll(b) - isAll(a) || a.label.localeCompare(b.label);

/** What the request was taken to mean, with chips to correct it. onSearch is null when there is nothing new to search. */
export default function Understood({ options, picked, hints, onChange, onSearch }) {
  const [used, setUsed] = useState([]); // suggestions and choices that were taken
  const { types, cities, withoutWebsite } = picked;
  const summary = [types.map((type) => type.label).join(', '), placeLabel(cities, options.groups), withoutWebsite && 'no website']
    .filter(Boolean).join(' | ');
  const open = (hint) => !used.includes(hint);

  function add(kind, items, instead = []) {
    const kept = picked[kind].filter((item) => !instead.includes(item.id));
    const list = [...kept, ...items.filter((item) => !kept.some((x) => x.id === item.id))];
    // "All types" cannot be combined with other types, so the newest choice replaces it, or the others.
    onChange({ ...picked, [kind]: list.filter((item) => isAll(item) === isAll(list.at(-1))) });
  }
  const remove = (kind, item) => onChange({ ...picked, [kind]: picked[kind].filter((x) => x !== item) });

  /** Take what a hint offers. instead: the ids of the cities that it replaces. */
  function accept(hint, kind, items, instead) {
    add(kind, items, instead);
    setUsed([...used, hint]);
  }

  return (
    <section className="panel" aria-labelledby="understood">
      <h2 id="understood">What I understood</h2>
      <p className="summary">{summary}</p>
      <ul className="notes" aria-live="polite">
        {hints.notes.map((note) => <li key={note}>{note}</li>)}
        {hints.suggestions.filter(open).map((suggestion) => (
          <li key={suggestion.word}>
            Instead of “{suggestion.word}”, did you mean{' '}
            <button type="button" className="link"
              onClick={() => accept(suggestion, suggestion.kind === 'place' ? 'cities' : 'types', suggestion.items)}>
              {suggestion.label}
            </button>?
          </li>
        ))}
        {hints.choices.filter(open).map((choice) => (
          <li key={choice.word}>
            {choice.chosen ? `I took ${choice.word} as ${choice.chosen}. Or did you mean ` : `Which ${choice.word} do you mean? `}
            {choice.options.map((option, n) => (
              <span key={option.label}>
                {n > 0 && ' · '}
                <button type="button" className="link" onClick={() => accept(choice, 'cities', option.cities, choice.cities)}>{option.label}</button>
              </span>
            ))}
            {choice.chosen && '?'}
          </li>
        ))}
        {!cities.length && !hints.choices.some((choice) => !choice.chosen) && hints.questions.place && <li>{hints.questions.place}</li>}
        {!types.length && hints.questions.type && (
          <li>
            {hints.questions.type} Choose below, or take{' '}
            <button type="button" className="link" onClick={() => add('types', [ALL])}>all types</button>.
          </li>
        )}
      </ul>
      <Picker title="Types" missing="Choose a type" items={types} onRemove={(item) => remove('types', item)}>
        <select aria-label="Add a type" value="" onChange={(event) => add('types', options.types.filter((type) => type.id === event.target.value))}>
          <option value="">Add a type…</option>
          {[...options.types].sort(byLabel).map((type) => <option key={type.id} value={type.id}>{type.label}</option>)}
        </select>
      </Picker>
      <Picker title="Places" missing="Choose a place" items={cities} onRemove={(item) => remove('cities', item)}>
        <PlacePicker onAdd={(items) => add('cities', items)} />
      </Picker>
      <div className="picker" role="radiogroup" aria-label="Website">
        <span className="picker-label">Website</span>
        {[[false, 'Has its own'], [true, 'Has none']].map(([value, label]) => (
          <label key={label} className="choice">
            <input type="radio" name="website" checked={withoutWebsite === value} onChange={() => onChange({ ...picked, withoutWebsite: value })} />
            {label}
          </label>
        ))}
      </div>
      {onSearch && (
        <button type="button" className="primary apply" disabled={!types.length || !cities.length} onClick={onSearch}>
          Search with these
        </button>
      )}
    </section>
  );
}

function Picker({ title, missing, items, onRemove, children }) {
  return (
    <div className="picker" role="group" aria-label={title}>
      <span className="picker-label">{title}</span>
      <div className="chips">
        {items.map((item) => (
          <span key={item.id} className="chip">
            {item.label}
            <button type="button" aria-label={`Remove ${item.label}`} onClick={() => onRemove(item)}>×</button>
          </span>
        ))}
        {!items.length && <span className="chip-missing">{missing}</span>}
      </div>
      {children}
    </div>
  );
}

/** "Delhi NCR" when a whole group is chosen, "Germany (10 cities)" for many cities, otherwise their names. */
function placeLabel(cities, groups) {
  let left = cities;
  const names = [];
  for (const group of groups) {
    if (group.cities.every((id) => left.some((city) => city.id === id))) {
      names.push(group.label);
      left = left.filter((city) => !group.cities.includes(city.id));
    }
  }
  for (const country of new Set(left.map((city) => city.country))) {
    const found = left.filter((city) => city.country === country);
    if (country && found.length > 4) names.push(`${country} (${found.length} cities)`);
    else names.push(...found.map((city) => city.label));
  }
  return names.join(names.some((name) => name.includes(',')) ? '; ' : ', ');
}
