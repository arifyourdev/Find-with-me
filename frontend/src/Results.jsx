import { Fragment, useEffect, useState } from 'react';
import { api } from './api.js';
import Check from './Check.jsx';
import Progress from './Progress.jsx';

const PAGE = 100;
const NETWORKS = { instagram: 'Instagram', facebook: 'Facebook', youtube: 'YouTube', linkedin: 'LinkedIn', x: 'X', tiktok: 'TikTok' };
// "without" says which kind of search a column belongs to; columns that have no "without" are always shown.
// A column with "numbers" is only shown when there are some, and starts with the largest when it is sorted.
const COLUMNS = [
  { id: 'company', label: 'Company', cell: (c) => <bdi>{c.company}</bdi> },
  { id: 'website', label: 'Website', without: false, cell: (c) => <><Link to={c.website}>{breakable(c.domain)}</Link><Findings site={c.site} /></> },
  { id: 'phone', label: 'Phone', cell: (c) => c.phone },
  { id: 'email', label: 'Email', cell: (c) => c.email && <a href={`mailto:${c.email}`}>{breakable(c.email)}</a> },
  { id: 'instagram', label: 'Instagram followers', numbers: true, cell: (c) => followers(c, 'instagram') },
  { id: 'youtube', label: 'YouTube subscribers', numbers: true, cell: (c) => followers(c, 'youtube') },
  { id: 'links', label: 'Social media', unsorted: true, cell: pages },
  { id: 'type', label: 'Type', cell: (c) => c.types.map((type) => <span key={type} className="tag">{type}</span>) },
  { id: 'city', label: 'City', cell: (c) => c.cities.join(', ') },
  { id: 'address', label: 'Address', cell: (c) => c.address && <bdi>{c.address}</bdi> },
  { id: 'google', label: 'Google', without: true, unsorted: true, cell: (c) => <Link to={c.google}>Look up</Link> },
];

const number = (value) => value.toLocaleString();
const hostOf = (url) => url.replace(/^https?:\/\/(www\.)?/i, '').split('/')[0];

/** An address that may continue on the next line after its "@" and before its dots, instead of in the middle of a word. */
function breakable(address) {
  return address.split(/(?<=@)|(?=\.)/).map((part, place) => <Fragment key={place}>{place > 0 && <wbr />}{part}</Fragment>);
}

function followers(company, network) {
  const count = company.followers?.[network];
  return count === undefined ? '' : <Link to={company.links[network]}>{number(count)}</Link>;
}

/** Links to the social media profiles of a company, and to its page in a directory if it has no website. */
function pages(company) {
  const links = Object.entries(company.links ?? {}).map(([network, url]) => <Link key={network} to={url}>{NETWORKS[network]}</Link>);
  if (company.page) links.push(<Link key="page" to={company.page}>{hostOf(company.page)}</Link>);
  return links.length ? links : '';
}

/** The results of one finished search. The server filters and sorts, for the table and the CSV alike. */
export default function Results({ job, onRefresh }) {
  const [view, setView] = useState({ city: '', type: '', contact: '', site: '', sort: 'company', dir: 'asc' });
  const [limit, setLimit] = useState(PAGE);
  const [version, setVersion] = useState(0); // goes up when a check has found out more
  const [answer, setAnswer] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let current = true; // false once a newer view has been asked for
    api(`jobs/${job}/results?${new URLSearchParams({ ...view, limit })}`).then(
      (data) => { if (current) { setAnswer(data); setError(''); } },
      (problem) => { if (current) setError(problem.message); },
    );
    return () => { current = false; };
  }, [job, view, limit, version]);

  function show(change) {
    setView({ ...view, ...change });
    setLimit(PAGE);
  }

  const problem = error && <p className="notice error" role="alert">{error}</p>;
  if (!answer) return problem || <Progress message="Loading the results" />;
  const { companies, matching, total, without_website: without } = answer;
  const noun = without ? ['business', 'businesses'] : ['company', 'companies'];
  const notices = answer.notices.map((notice) => <p key={notice} className="notice" role="status">{notice}</p>);
  if (!total) {
    return (
      <>
        <p className="notice" role="status">
          No {noun[1]} {!without && 'with their own website '}were found for {answer.summary}. Try another type or a nearby city.
        </p>
        {notices}
      </>
    );
  }

  const columns = COLUMNS.filter((column) => (column.without === undefined || column.without === without)
    && (!column.numbers || answer.numbers.includes(column.id)));
  const left = matching - companies.length;
  return (
    <section aria-labelledby="count">
      {problem}
      {notices}
      {without && (
        <p className="notice">
          The open map data lists no website for these businesses. Some may still have one, so look them up on Google
          before you contact them.
        </p>
      )}
      <Check job={job} view={view} answer={answer} onDone={() => setVersion(version + 1)} />
      <div className="toolbar">
        <h2 id="count" aria-live="polite">
          {matching === total ? number(total) : `${number(matching)} of ${number(total)}`} {noun[total === 1 ? 0 : 1]}
        </h2>
        <div className="filters">
          <Filter label="City" all="All cities" items={answer.cities} value={view.city} onChange={(city) => show({ city })} />
          <Filter label="Type" all="All types" items={answer.types} value={view.type} onChange={(type) => show({ type })} />
          <Filter label="Contact" all="All" items={answer.contacts} value={view.contact} onChange={(contact) => show({ contact })} />
          {answer.sites.length > 0 && (
            <Filter label="Website check" all="All" items={answer.sites} value={view.site} onChange={(site) => show({ site })} />
          )}
          <a className="button" href={`/api/jobs/${job}/csv?${new URLSearchParams(view)}`} download>Download CSV</a>
        </div>
      </div>
      {matching ? (
        <div className="table-box">
          <table>
            <thead>
              <tr>
                {columns.map(({ id, label, unsorted, numbers }) => {
                  if (unsorted) return <th key={id} scope="col"><span>{label}</span></th>;
                  const active = view.sort === id;
                  const ascending = view.dir === 'asc';
                  const next = active ? !ascending : !numbers;
                  return (
                    <th key={id} scope="col" aria-sort={active ? (ascending ? 'ascending' : 'descending') : 'none'}>
                      <button type="button" onClick={() => show({ sort: id, dir: next ? 'asc' : 'desc' })}>{label}</button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {companies.map((company, row) => (
                <tr key={row}>
                  {columns.map(({ id, label, cell }) => {
                    const content = cell(company);
                    return <td key={id} data-label={label} className={`is-${id}${content ? '' : ' empty'}`}>{content}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="notice" role="status">No {noun[1]} match these filters.</p>}
      {left > 0 && (
        <button type="button" className="button more" onClick={() => setLimit(limit + PAGE)}>Show {Math.min(left, PAGE)} more</button>
      )}
      <p className="muted source">
        Data: Overture Maps Places, release {answer.releases.join(', ')}. City list: GeoNames.
        {answer.numbers.length > 0 && ` Follower numbers: ${answer.numbers.map((network) => NETWORKS[network]).join(' and ')}.`}{' '}
        <button type="button" className="link" onClick={onRefresh}>Download the data again</button>
      </p>
    </section>
  );
}

function Filter({ label, all, items, value, onChange }) {
  return (
    <label>
      {label}{' '}
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{all}</option>
        {items.map((item) => <option key={item.name} value={item.name}>{item.name} ({number(item.count)})</option>)}
      </select>
    </label>
  );
}

/** What the check found out about a website: problems first, then what it is made with. */
function Findings({ site }) {
  if (!site) return null;
  const nothing = site.unknown ? 'Could not be checked' : 'Works';
  return (
    <div className="findings">
      {site.problems.map((text) => <span key={text} className="tag bad">{text}</span>)}
      {site.uses.map((text) => <span key={text} className="tag">{text}</span>)}
      {!site.problems.length && !site.uses.length && <span className="tag">{nothing}</span>}
    </div>
  );
}

/** A link, but only to http and https addresses. */
function Link({ to, children }) {
  if (!/^https?:\/\//i.test(to)) return children;
  return <a href={to} target="_blank" rel="noopener noreferrer nofollow">{children}</a>;
}
