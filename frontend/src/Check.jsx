import { useEffect, useState } from 'react';
import { api } from './api.js';
import Progress from './Progress.jsx';

const NAMES = { instagram: 'Instagram', youtube: 'YouTube' };
const number = (value) => value.toLocaleString();

/** Starts a check of the websites and followers of the companies in the list, and shows how far it is. */
export default function Check({ job, view, answer, onDone }) {
  const { to_check: open, check_limit: limit, without_website: without, missing_keys: missing } = answer;
  const [status, setStatus] = useState({ state: 'none' });
  const [error, setError] = useState('');
  const [started, setStarted] = useState(0); // goes up with every check, which starts the effect again

  // The check runs on the server, so a page that was reloaded finds it again.
  useEffect(() => {
    let current = true;
    let ran = false;
    let failures = 0;
    let timer;
    async function look() {
      try {
        const now = await api(`jobs/${job}/check`);
        if (!current) return;
        failures = 0;
        setStatus(now);
        if (now.state !== 'running') {
          if (ran || started) onDone();
          return;
        }
        ran = true;
      } catch (problem) {
        if (!current) return;
        failures += 1;
        if (!problem.temporary || failures > 5) {
          setStatus({ state: 'none' });
          setError(problem.message);
          return;
        }
      }
      timer = setTimeout(look, 1000);
    }
    look();
    return () => { current = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- onDone is a new function every time, but does the same
  }, [job, started]);

  async function start() {
    setError('');
    setStatus({ state: 'running', message: 'Starting the check' });
    try {
      await api(`jobs/${job}/check?${new URLSearchParams(view)}`, {});
      setStarted(started + 1);
    } catch (problem) {
      setStatus({ state: 'none' });
      setError(problem.message);
    }
  }

  const problems = [error, status.state === 'error' && status.message, ...(status.notices ?? [])].filter(Boolean);
  if (without && !open && !problems.length && status.state !== 'running') return null; // nothing that could be looked up
  const now = Math.min(open, limit);
  const names = (networks) => networks.map((network) => NAMES[network]).join(' and ');
  const asked = names(Object.keys(NAMES).filter((network) => !missing.includes(network)));
  return (
    <>
      {status.state === 'running' ? <Progress {...status} /> : (
        <section className="panel check" aria-labelledby="check">
          <div>
            <h2 id="check">{without ? 'Follower numbers' : 'Website check'}</h2>
            <p>
              {open > 0 && (without ? `Asks ${asked} how many followers these businesses have. `
                : 'Opens each company’s website to find email addresses and social media links, and shows which '
                + 'websites no longer exist or have problems. Allow one to two minutes for 200 websites. ')}
              {open > now && `${number(open)} companies in this list are not checked yet.`}
              {!open && 'All companies in this list have been checked.'}
            </p>
            {missing.length > 0 && (
              <p className="muted">
                Follower numbers from {names(missing)} need a free key of your own. README.md explains how to get it.
              </p>
            )}
          </div>
          {open > 0 && (
            <button type="button" className="button" onClick={start}>
              {without ? `Look up ${number(now)} ${now === 1 ? 'business' : 'businesses'}`
                : `Check ${number(now)} ${now === 1 ? 'website' : 'websites'}`}
            </button>
          )}
        </section>
      )}
      {problems.map((problem) => <p key={problem} className="notice error" role="alert">{problem}</p>)}
    </>
  );
}
