import { useEffect, useId, useState } from 'react';
import { api } from './api.js';

/** A text field that finds cities, states and countries while you type. Empty, it lists the main countries. */
export default function PlacePicker({ onAdd }) {
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState({ text: null, places: [] }); // the places, and the text they were found for
  const [active, setActive] = useState(-1); // the marked row
  const id = useId();
  const current = found.text === text;
  const listed = open && found.places.length > 0;

  useEffect(() => {
    if (!open || current) return undefined;
    let wanted = true; // false once something else has been typed
    const timer = setTimeout(() => {
      api(`places?${new URLSearchParams({ q: text })}`).then((places) => {
        if (!wanted) return;
        setFound({ text, places });
        setActive(text.trim() ? 0 : -1);
      }, () => {}); // a server that is down is reported when searching
    }, 120);
    return () => { wanted = false; clearTimeout(timer); };
  }, [text, open, current]);

  function choose(place) {
    onAdd(place.cities);
    setText('');
    setActive(-1);
    setOpen(false);
  }

  function onKeyDown(event) {
    const count = found.places.length;
    if (event.key === 'Escape' && open) setOpen(false);
    else if (event.key === 'Enter') {
      if (open && current && found.places[active]) choose(found.places[active]);
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (listed) {
        const row = event.key === 'ArrowDown' ? (active + 1) % count : (active > 0 ? active : count) - 1;
        setActive(row);
        document.getElementById(`${id}-${row}`)?.scrollIntoView({ block: 'nearest' });
      }
      setOpen(true);
    } else return;
    event.preventDefault();
  }

  return (
    <div className="place-picker">
      <input type="text" role="combobox" aria-label="Add a city, state or country" aria-autocomplete="list" aria-expanded={listed}
        aria-controls={id} aria-activedescendant={listed && active >= 0 ? `${id}-${active}` : undefined} placeholder="Add a city, state or country…"
        autoComplete="off" spellCheck="false" maxLength={100} value={text} onKeyDown={onKeyDown}
        onChange={(event) => { setText(event.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onBlur={() => setOpen(false)} />
      <ul id={id} role="listbox" aria-label="Places" hidden={!listed}>
        {found.places.map((place, row) => (
          <li key={place.label} id={`${id}-${row}`} role="option" aria-selected={row === active}
            // Before the field loses the focus, which would close the list
            onMouseDown={(event) => { event.preventDefault(); choose(place); }} onMouseEnter={() => setActive(row)}>
            {place.label}
          </li>
        ))}
      </ul>
      <p className="place-picker-empty" role="status">
        {open && current && text.trim() && !found.places.length ? 'No place with that name. Try the nearest larger city.' : ''}
      </p>
    </div>
  );
}
