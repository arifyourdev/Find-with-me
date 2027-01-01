import { useEffect, useRef, useState } from 'react';
import { api } from './api.js';
import Progress from './Progress.jsx';
import Results from './Results.jsx';
import Understood from './Understood.jsx';

const EXAMPLES = [
  'list me all Delhi NCR Software and Digital Marketing companies',
  'beauty salons in Noida without a website',
  'IT companies in Bengaluru',
  'dentists in London',
  'real estate companies in Dubai',
  'restaurants in Austin, Texas without a website',
];

const NO_HINTS = { notes: [], questions: {}, suggestions: [], choices: [] };
const ids = (items) => items.map((item) => item.id);
const key = (picked) => `${ids(picked.types)}|${ids(picked.cities)}|${picked.withoutWebsite}`;
const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

export default function App() {
  const [saved] = useState(recall); // the search from before the page was reloaded, if there was one
  const [options, setOptions] = useState({ groups: [], types: [] });
  const [text, setText] = useState(saved?.text ?? '');
  const [picked, setPicked] = useState(saved?.picked ?? null); // { types, cities, withoutWebsite } as shown on the page
  const [searched, setSearched] = useState(saved?.picked ?? null); // the same for the last search
  const [hints, setHints] = useState(NO_HINTS);
  const [progress, setProgress] = useState(saved ? { message: 'Picking up your last search' } : null);
  const [error, setError] = useState('');
  const [job, setJob] = useState(''); // the finished search whose results are shown

  // Goes up with every new request, so that late answers to an older one are ignored.
  const run = useRef(0);

  useEffect(() => {
    api('options').then(setOptions, (problem) => setError(problem.message));
    if (saved) begin((active) => follow(saved.job, active));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the page opens
  }, []);

  async function begin(task) {
    run.current += 1;
    const mine = run.current;
    const active = () => mine === run.current;
    try {
      await task(active);
    } catch (problem) {
      if (!active()) return;
      remember(null);
      setProgress(null);
      setSearched(null);
      setError(problem.message);
    }
  }

  function clear(message) {
    remember(null);
    setError('');
    setJob('');
    setProgress({ message });
  }

  function understand(request) {
    clear('Reading your request');
    begin(async (active) => {
      const answer = await api('parse', { text: request });
      if (!active()) return;
      const found = { types: answer.types, cities: answer.cities, withoutWebsite: answer.without_website };
      setPicked(found);
      setSearched(null);
      setHints(answer);
      if (answer.confirm) setProgress(null);
      else await search(found, request, false, active);
    });
  }

  function searchAgain(wanted, refresh = false) {
    clear('Starting the search');
    setPicked(wanted);
    setHints(NO_HINTS);
    begin((active) => search(wanted, text, refresh, active));
  }

  async function search(wanted, request, refresh, active) {
    setSearched(wanted);
    const started = await api('search', {
      cities: ids(wanted.cities), types: ids(wanted.types), without_website: wanted.withoutWebsite, refresh,
    });
    if (!active()) return;
    remember({ job: started.job, text: request, picked: wanted });
    await follow(started.job, active);
  }

  /** Show the progress of a search until it is finished. */
  async function follow(id, active) {
    for (let round = 0, failures = 0; ; round += 1) {
      try {
        const status = await api(`jobs/${id}`);
        if (!active()) return;
        if (status.state === 'error') throw new Error(status.message);
        if (status.state === 'done') break;
        failures = 0;
        setProgress(status);
      } catch (problem) {
        failures += 1;
        if (!problem.temporary || failures > 5) throw problem;
      }
      await sleep(round < 6 ? 400 : 1500);
      if (!active()) return;
    }
    setProgress(null);
    setJob(id);
  }

  return (
    <>
      <header className="hero">
        <div className="wrap">
          <h1>Find With Me</h1>
          <p className="lead">Say what you need and where, anywhere in the world. Get companies with their websites, or businesses that have none.</p>
          <form className="search" role="search" onSubmit={(event) => {
            event.preventDefault();
            if (text.trim()) understand(text);
          }}>
            <label className="sr-only" htmlFor="q">What are you looking for?</label>
            <input id="q" type="search" value={text} onChange={(event) => setText(event.target.value)} maxLength={300}
              autoComplete="off" autoFocus required placeholder="e.g. software companies in Noida or Berlin" />
            <button className="primary" type="submit">Search</button>
          </form>
          <div className="examples" role="group" aria-label="Example searches">
            {EXAMPLES.map((example) => (
              <button key={example} type="button" className="example" onClick={() => { setText(example); understand(example); }}>
                {example}
              </button>
            ))}
          </div>
        </div>
      </header>

      <main className="wrap">
        {picked && (
          <Understood options={options} picked={picked} hints={hints} onChange={setPicked}
            onSearch={searched && key(picked) === key(searched) ? null : () => searchAgain(picked)} />
        )}
        <div role="alert">{error && <p className="notice error">{error}</p>}</div>
        {progress && <Progress {...progress} />}
        {job && <Results key={job} job={job} onRefresh={() => searchAgain(searched, true)} />}
      </main>
    </>
  );
}

// A search is kept for this browser tab, so that reloading the page picks it up again.
const STORE = 'company-finder-search';

function remember(search) {
  try {
    if (search) sessionStorage.setItem(STORE, JSON.stringify(search));
    else sessionStorage.removeItem(STORE);
  } catch { /* storage is switched off: the search is simply not remembered */ }
}

function recall() {
  try {
    const search = JSON.parse(sessionStorage.getItem(STORE));
    if (!search?.job || !search.picked) return null;
    return { ...search, picked: { withoutWebsite: false, ...search.picked } };
  } catch {
    return null;
  }
}
