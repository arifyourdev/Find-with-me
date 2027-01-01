import { useEffect, useState } from 'react';
import { api } from './api.js';
import Progress from './Progress.jsx';

const PAGE = 100;
// "without" says which kind of search a column belongs to; columns that have no "without" are always shown.
const COLUMNS = [
  { id: 'company', label: 'Company', cell: (c) => <bdi>{c.company}</bdi> },
  { id: 'website', label: 'Website', without: false, cell: (c) => <Link to={c.website}>{c.domain}</Link> },
  { id: 'phone', label: 'Phone', cell: (c) => c.phone },
  { id: 'type', label: 'Type', cell: (c) => c.types.map((type) => <span key={type} className="tag">{type}</span>) },
  { id: 'city', label: 'City', cell: (c) => c.cities.join(', ') },
  { id: 'address', label: 'Address', cell: (c) => c.address && <bdi>{c.address}</bdi> },
  { id: 'page', label: 'Other page', without: true, unsorted: true, cell: (c) => c.page && <Link to={c.page}>{hostOf(c.page)}</Link> },
  { id: 'google', label: 'Google', without: true, unsorted: true, cell: (c) => <Link to={c.google}>Look up</Link> },
];

const number = (value) => value.toLocaleString();
const hostOf = (url) => url.replace(/^https?:\/\/(www\.)?/i, '').split('/')[0];

/** The results of one finished search. The server filters and sorts, for the table and the CSV alike. */
export default function Results({ job, onRefresh }) {
  const [view, setView] = useState({ city: '', type: '', sort: 'company', dir: 'asc' });
  const [limit, setLimit] = useState(PAGE);
  const [answer, setAnswer] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let current = true; // false once a newer view has been asked for
    api(`jobs/${job}/results?${new URLSearchParams({ ...view, limit })}`).then(
      (data) => { if (current) { setAnswer(data); setError(''); } },
      (problem) => { if (current) setError(problem.message); },
    );
    return () => { current = false; };
  }, [job, view, limit]);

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

  const columns = COLUMNS.filter((column) => column.without === undefined || column.without === without);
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
      <div className="toolbar">
        <h2 id="count" aria-live="polite">
          {matching === total ? number(total) : `${number(matching)} of ${number(total)}`} {noun[total === 1 ? 0 : 1]}
        </h2>
        <div className="filters">
          <Filter label="City" all="All cities" items={answer.cities} value={view.city} onChange={(city) => show({ city })} />
          <Filter label="Type" all="All types" items={answer.types} value={view.type} onChange={(type) => show({ type })} />
          <a className="button" href={`/api/jobs/${job}/csv?${new URLSearchParams(view)}`} download>Download CSV</a>
        </div>
      </div>
      {matching ? (
        <div className="table-box">
          <table>
            <thead>
              <tr>
                {columns.map(({ id, label, unsorted }) => {
                  if (unsorted) return <th key={id} scope="col"><span>{label}</span></th>;
                  const active = view.sort === id;
                  const ascending = view.dir === 'asc';
                  return (
                    <th key={id} scope="col" aria-sort={active ? (ascending ? 'ascending' : 'descending') : 'none'}>
                      <button type="button" onClick={() => show({ sort: id, dir: active && ascending ? 'desc' : 'asc' })}>{label}</button>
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
        Data: Overture Maps Places, release {answer.releases.join(', ')}. City list: GeoNames.{' '}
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

/** A link, but only to http and https addresses. */
function Link({ to, children }) {
  if (!/^https?:\/\//i.test(to)) return children;
  return <a href={to} target="_blank" rel="noopener noreferrer nofollow">{children}</a>;
}
