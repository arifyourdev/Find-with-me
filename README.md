# Find With Me

Type a request such as **"list me all Delhi NCR Software and Digital Marketing companies"** and get a table of
matching companies with their own websites. Or ask for the opposite, such as **"beauty salons in Noida without a website"**,
and get businesses that have none. It works for cities, states and countries all over the world: "dentists in London",
"restaurants in Texas", "software companies in Germany". The data comes from
[Overture Maps Places](https://docs.overturemaps.org/guides/places/) (free and open, no API key).

Each company comes with its phone number, email address and social media links, if they are known. One more click checks the
companies' websites: which ones no longer exist, what they are made with, and what is missing. With free keys of your own you
also see how many followers a company has on Instagram and YouTube.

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
- **CSV:** it has the companies that the filters show, in the same order. Cells starting with `=`, `+`, `-` or `@` get a
  leading `'` so that spreadsheets do not run them. This includes phone numbers such as `+91…`.

## Email addresses, social media and the website check

The map data already has an email address for about half of the companies. **Check 200 websites** finds more: it opens the
homepages of the companies, and their contact pages if needed, and adds what it finds to the table and the CSV.

| In the table | Meaning |
|---|---|
| No longer exists | The address is not in use any more |
| Expired or empty | For sale, suspended, "coming soon", or taken over by somebody else |
| Does not answer, Shows an error | Tried twice |
| Only forwards elsewhere | Leads to a social media or directory page |
| Security warning | Browsers warn every visitor, because the certificate is out of date or belongs to another name |
| Not made for phones | The page does not adapt to small screens |
| WordPress, Shopify, Wix … | What the website is made with, if that can be recognised |
| Google Analytics, Facebook pixel | The homepage has Google's code for counting visitors, or Facebook's code for its ads |
| Could not be checked | The website does not let programs in. It may work well in your browser. |

- **Up to 200 companies at a time**, in the order of the table, so filter and sort it first. This takes one to two minutes.
  Click again for the next 200.
- **Email addresses are not tested**, so some will not work any more. Many countries have rules for advertising by email. In
  Germany, for example, even companies have to agree first. Check the rules before you write to many companies.
- **"No Google Analytics" and "No Facebook pixel"** mean that the homepage does not show them to this tool. Some websites load
  them only after a visitor has accepted cookies.
- **Only the companies' own websites are opened**, never Google, Facebook, Instagram or LinkedIn pages, which forbid copying by
  programs. If a website asks programs to stay out (`robots.txt`), or hides its email address from them, this is respected.
- **The findings are saved** in `data/checks.db` and also appear in later searches. They are deleted after 30 days. Websites that
  did not answer, showed an error or could not be checked can be checked again after one day.

## Follower numbers

The links to social media work without any setup. For the numbers, YouTube and Instagram ask for a free key of your own. Without
keys, everything else works as usual. Facebook, LinkedIn, X and TikTok do not offer these numbers to small tools like this one.

Paste your keys into the file `data/keys.txt`, right after the `=` signs, and save it. The tool creates this file when it shows
its first results. You do not need to restart anything. Then click the check button again: it now also looks up the followers.
**Keep the keys private.** Git leaves out the `data` folder, so they are not uploaded with the project.

### YouTube (about 5 minutes)

1. Open the [Google Cloud console](https://console.cloud.google.com/), sign in with a Google account and create a project.
2. Go to **APIs & Services > Library**, search for **YouTube Data API v3** and click **Enable**.
3. Go to **APIs & Services > Credentials** and click **Create credentials > API key**.
4. Under **API restrictions**, choose **Restrict key** and select only **YouTube Data API v3**. Leave **Application restrictions**
   on **None**.
5. Copy the key into `data/keys.txt`, after `YOUTUBE_KEY=`.

YouTube rounds the numbers down to three digits (123,000 for 123,456), and channels can hide them. Addresses such as
`youtube.com/c/name` cannot be looked up.

### Instagram (about 30 minutes)

Instagram only gives these numbers to owners of a professional account, and only for other professional accounts (business or
creator). These steps follow [Meta's guide](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started)
from January 2027. They could not be tried out here, and Meta often changes its pages, so names may differ.

1. In the Instagram app, switch your own account to a professional account. This is free.
2. Open [Meta for Developers](https://developers.facebook.com/apps) and click **Create App**. Enter a name and your email address.
3. As the use case, choose **Manage messaging & content on Instagram**, then choose or create a business portfolio, and go on to
   the dashboard.
4. Open **Use cases > Manage messaging & content on Instagram > Customize > API setup with Unified login**.
5. Under **Generate access tokens**, click **Add account** and add your own Instagram account. Accept the invitation on
   instagram.com: **Settings > Website permissions > Apps and websites > Tester invites**.
6. Back in the dashboard, click **Generate token**. Copy it at once into `data/keys.txt`, after `INSTAGRAM_TOKEN=`, because Meta
   shows it only once.

The key needs the permissions `instagram_basic` and `instagram_manage_insights`, and with a Facebook page also
`pages_read_engagement`. As long as only you use the app, Meta does not have to review it. Depending on the settings of the app,
the key can expire; the page then tells you, and you repeat step 6.

**If your Instagram account is connected to a Facebook page**, there is a second way: in the
[Graph API Explorer](https://developers.facebook.com/tools/explorer), select your app, add the three permissions above and
`pages_show_list`, and click **Generate Access Token**. Such a key is valid for a few hours, or about 60 days after you extend it.

Instagram allows about 200 look-ups per hour. If they are used up, the page says so; check the rest an hour later.

## Businesses without a website

Say it in the request ("without a website", "no website"), or choose **Has none** under "What I understood".

- **"No website" means that the open data lists none.** It is not proof. A social media or directory page does not count as
  a website; the table shows it under "Social media".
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
│   ├── contacts.py            recognises email addresses and social media profiles
│   ├── checks.py              checks the companies of a search in the background and saves what it finds
│   ├── website.py             opens one website and notes what it says
│   ├── followers.py           asks YouTube and Instagram for follower numbers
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
└── data/                      saved cities, searches, checks, your keys and logs (created while running)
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
| YouTube / Instagram did not accept the key | Copy the key into `data/keys.txt` again, without spaces or line breaks, or make a new one |
| Anything else | See `data/logs/engine.log` and the window or log of the server |

## Credits

- Businesses: © Overture Maps Foundation and its contributors. See the
  [attribution page](https://docs.overturemaps.org/attribution/) before republishing the data.
- Cities, states and countries in `engine/world.json`: made from [GeoNames](https://www.geonames.org/),
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), changed and shortened.
- Domain endings: [Public Suffix List](https://publicsuffix.org/), [Mozilla Public License 2.0](https://mozilla.org/MPL/2.0/).
