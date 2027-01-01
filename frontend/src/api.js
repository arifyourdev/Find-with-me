/** Call the server. With a body it is a POST. Fails with an Error whose message can be shown as it is. */
export async function api(path, body) {
  let response;
  try {
    response = await fetch(`/api/${path}`, body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'company-finder' },
      body: JSON.stringify(body),
    });
  } catch {
    throw unreachable();
  }
  // 502 to 504 come from a proxy in front of the server while the server itself is down.
  if (response.status >= 502 && response.status <= 504) throw unreachable();
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(data?.message || 'The server gave an unexpected answer. Please try again.');
  }
  return data;
}

function unreachable() {
  return Object.assign(new Error('Cannot reach the server. Is it still running?'), { temporary: true });
}
