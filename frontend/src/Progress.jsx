/** The progress panel. Only the message is needed; the rest comes from the server while a search or a check runs. */
export default function Progress({ message, stage, percent, elapsed, cities, done, total }) {
  const downloading = stage === 'download';
  const counting = stage === 'check' && total > 0;
  const share = downloading ? percent : counting ? (100 * done) / total : 0;
  const details = [
    downloading && `${percent}%`,
    counting && `${done} of ${total}`,
    elapsed !== undefined && `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')}`,
  ].filter(Boolean);
  return (
    <section className="panel">
      <p className="progress-text">
        {/* Only the message is announced by screen readers, not every tick of the clock. */}
        <span id="progress-text" aria-live="polite">{message}</span>
        {details.map((detail) => ` · ${detail}`)}
      </p>
      <progress max="100" value={share > 0 ? share : undefined} aria-labelledby="progress-text" />
      {downloading && (
        <>
          <ul className="progress-cities">
            {cities.map((city) => <li key={city.name} className={`is-${city.state}`}>{city.name}: {city.state}</li>)}
          </ul>
          <p className="muted">
            The first search in a city downloads its data, which can take several minutes. It is saved, so the next
            search there is fast. You can reload this page meanwhile.
          </p>
        </>
      )}
    </section>
  );
}
