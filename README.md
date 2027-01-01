# Find With Me

Type a request such as **"list me all Delhi NCR Software and Digital Marketing companies"** and get a table of
matching companies with their own websites. Or ask for the opposite, such as **"beauty salons in Noida without a website"**,
and get businesses that have none. It works for cities, states and countries all over the world: "dentists in London",
"restaurants in Texas", "software companies in Germany". The data comes from
[Overture Maps Places](https://docs.overturemaps.org/guides/places/) (free and open, no API key).

- **Page:** React, built with Vite
- **Server and search engine:** Python, with FastAPI and DuckDB

## What you need

- Python 3.11 or newer
- An internet connection the first time each city is searched
- About 70 MB of disk space, plus 5 to 20 MB for most large cities and up to 60 MB for the very largest (London, Tokyo)
- About 1.5 GB of free memory for a search in ten very large cities at once; much less for a single city
- Your own computer or a VPS. Shared hosting usually will not work, because the server has to keep running.
- Node.js 22 or newer, but **only to change the page**. The finished page is included in `frontend/dist`.

## Set up on Windows

1. Install [Python](https://www.python.org/downloads/) and tick **Add python.exe to PATH**.
2. Double-click **start.bat**. The first start installs the Python packages, then the page opens at <http://localhost:8080>.

Keep the window open while you use the tool. Press Ctrl+C in it to stop.

## Set up on Linux

```bash
sudo apt install python3-venv
bash start.sh
```

Then open <http://localhost:8080>.

## Set up on a VPS (Ubuntu 24.04, Debian 12, or newer)

The Python server runs as a service that only the VPS itself can reach. nginx stands in front of it and asks for a password.
Copy the project to `/opt/company-finder` without the `.venv` and `frontend/node_modules` folders, then:

```bash
sudo apt update
sudo apt install python3-venv nginx apache2-utils
cd /opt/company-finder
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install -r requirements.txt
sudo useradd --system --no-create-home --shell /usr/sbin/nologin company-finder
sudo chown -R company-finder data          # the only folder the service may write to
sudo htpasswd -c /etc/nginx/company-finder.htpasswd yourname
```

Create `/etc/systemd/system/company-finder.service`:

```ini
[Unit]
Description=Find With Me
Wants=network-online.target
After=network-online.target

[Service]
User=company-finder
WorkingDirectory=/opt/company-finder
ExecStart=/opt/company-finder/.venv/bin/python server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Create `/etc/nginx/sites-available/company-finder`, with your own domain in place of `finder.example.com`:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name finder.example.com;
    auth_basic "Find With Me";
    auth_basic_user_file /etc/nginx/company-finder.htpasswd;

    location / {
        proxy_pass http://127.0.0.1:8080;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/company-finder /etc/nginx/sites-enabled/
sudo systemctl enable --now company-finder
sudo systemctl reload nginx
```

- **Keep the password.** The tool has no login of its own, and every search uses your server's bandwidth and processor.
- Add HTTPS (for example `sudo apt install certbot python3-certbot-nginx && sudo certbot --nginx`), or the password
  travels unencrypted.
- To see what the service prints: `sudo journalctl -u company-finder`

## Where it can search

- **Cities:** about 23,000 cities and towns in 222 countries. A search covers the city and the towns around it, for a very
  large city up to about 28 km from the centre, but it does not cross a national border or the border of a US state.
- **Countries and states** are too large to download as a whole, so each stands for its 10 biggest cities. You can add and
  remove cities before the search starts. Click the empty place field to see the 50 countries with the most businesses.
- **Names that several places share:** "dentists in Springfield" makes the page ask which one. "London" is taken as London,
  UK, and London in Canada is offered as well.
- **Not possible:** parts of a city ("Connaught Place", "sector 62"), whole continents, more than 30 cities in one search,
  and more than 100,000 companies in one result.
- **Some countries have little data.** Many businesses are missing in China, Iran, Uzbekistan, Yemen, Syria and much of
  Africa, for example Nigeria and Ethiopia. The results say so.
- **Language:** write the request in English. Places can also have their local name (München, São Paulo).

## How it behaves

- **First search in a city** downloads that city in the background and shows progress. You can reload the page meanwhile.
  Allow 10 to 30 seconds per large city on a 20 Mbit/s line, and 20 seconds more once for every new data release.
  Cities are saved in `data/cache/` and reused for 60 days; "Download the data again" fetches them sooner.
- **One row per website domain.** If a company has several listings, the most reliable one is shown and all its cities are listed.
- **Left out:** companies whose only website is a social media, directory or short-link page; schools, colleges and
  training institutes; places that have closed for good; listings Overture rates below 0.2 (of 1) for being real; and big
  chains where only a few of many branches match, such as a bank with one branch filed under "software".
- **If the place or type is missing**, the page asks for it. Possible typos are offered as suggestions, never assumed.
- **"All types"** stands for every kind of business. Parks, stations, cash machines, banks and housing blocks are left out.
- **CSV:** cells starting with `=`, `+`, `-` or `@` get a leading `'` so that spreadsheets do not run them. This includes
  phone numbers such as `+91…`.

## Businesses without a website

Say it in the request ("without a website", "no website"), or choose **Has none** under "What I understood".

- **"No website" means that the open data lists none.** It is not proof. A social media or directory page does not count as
  a website; the table shows it under "Other page".
- **Left out, because they probably do have a website:** businesses whose name or phone number also appears on a listing
  with a website, branches of brands that have one, and names that appear more than 10 times.
- **Also left out:** listings Overture rates below 0.5 (of 1) for being real, schools and training institutes, government
  offices, stations and post offices. A phone number shared by many businesses, such as a booking line, is left blank.
- **Google:** the tool cannot tell whether a business is listed on Google. Google's terms do not allow copying its
  listings into a list like this one, not even with its paid service. Instead, the "Look up" link in each row opens
  Google Maps with the name, city and postcode, so that you can check a business before you contact it.

## Files

```
company-finder/
├── start.bat, start.sh        start on your own computer
├── server.py                  web server: sends the page, starts searches, exports CSV
├── requirements.txt           Python packages
├── engine/
│   ├── company_finder.py      the search engine (also works on its own)
│   ├── places.py, words.py    finds places in a request
│   ├── cities.json            56 Indian cities with exact map boxes, Delhi NCR and other groups
│   ├── world.json             all other cities, states and countries
│   ├── types.json             company types, the words for them, Overture categories
│   ├── categories.json        Overture categories
│   ├── blocked_domains.txt    social media and directory sites
│   ├── hosted_domains.txt     website builders where every sub-domain is a company's own site
│   └── public_suffix_list.dat domain endings such as co.uk and com.au
├── frontend/
│   ├── src/                   the React page
│   ├── dist/                  the finished page that the server sends
│   └── package.json, package-lock.json, vite.config.js, index.html, public/
├── tests/                     automated tests
└── data/                      saved cities, searches and logs (created while running)
```

- **Add a city:** in India, copy an entry in `engine/cities.json` and set its box as `[west, south, east, north]`. Elsewhere,
  copy an entry in `engine/world.json`; its first line explains the fields.
- **Add a type:** copy an entry in `engine/types.json`.
- **Block a website:** add a line to `engine/blocked_domains.txt`.

Restart the server after changing these files.

## Changing the page

```
cd frontend
npm ci
npm run dev        shows changes at once (keep start.bat or start.sh running for the data)
npm run build      updates frontend/dist, which the server sends; restart the server afterwards
```

## The engine on its own

On Linux use `.venv/bin/python` instead.

```
.venv\Scripts\python engine\company_finder.py "software companies in Noida"
.venv\Scripts\python engine\company_finder.py "software companies in Noida" --csv noida.csv
.venv\Scripts\python engine\company_finder.py "software companies in Noida" --json
.venv\Scripts\python engine\company_finder.py "salons in Noida without a website" --csv salons.csv
.venv\Scripts\python engine\company_finder.py --places tex
```

## Tests

```
.venv\Scripts\python -m unittest discover -s tests
```

## Settings

Set these as environment variables (on a VPS: `Environment=NAME=value` lines under `[Service]`).

| Name | Normally | Meaning |
|---|---|---|
| `COMPANY_FINDER_PORT` | 8080 | Port of the web server |
| `COMPANY_FINDER_HOST` | localhost | Who can connect. Leave it, and use nginx to open the tool to others. |
| `COMPANY_FINDER_DATA` | `./data` | Folder for saved cities and searches |
| `COMPANY_FINDER_PARALLEL` | 3 | Cities downloaded at once. Use 1 on a small VPS. |
| `COMPANY_FINDER_MEMORY_MB` | 1024 | Memory limit per download. Use 512 on a small VPS. |
| `COMPANY_FINDER_MAX_JOBS` | 3 | Searches that may run at once |

## If something goes wrong

| Message | What to do |
|---|---|
| Could not start on port 8080 | It may already be running: open <http://localhost:8080>. Otherwise set another `COMPANY_FINDER_PORT`. |
| The data folder cannot be written to | Run the `chown` command above, and check the free disk space |
| Could not reach Overture Maps / The download failed | Check the internet connection and search again. Finished cities are kept. |
| Anything else | See `data/logs/engine.log` and the window or log of the server |

## Credits

- Businesses: © Overture Maps Foundation and its contributors. See the
  [attribution page](https://docs.overturemaps.org/attribution/) before republishing the data.
- Cities, states and countries in `engine/world.json`: made from [GeoNames](https://www.geonames.org/),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), changed and shortened.
- Domain endings: [Public Suffix List](https://publicsuffix.org/), [Mozilla Public License 2.0](https://mozilla.org/MPL/2.0/).
