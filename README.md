# NYC School Selection

[![Tests](https://github.com/inspectorG4dget/school-selection/actions/workflows/tests.yaml/badge.svg?branch=main)](https://github.com/inspectorG4dget/school-selection/actions/workflows/tests.yaml)

A Streamlit app that finds the NYC public and charter schools around an address and sorts them into quality tiers using
the city's School Quality Snapshot data.

Enter an address and the app:

1. draws your school district, your school zone(s) and (optionally) the neighbouring districts and zones on a map;
2. lists every school of the selected types and grades located in that area;
3. fetches each school's [School Quality Snapshot](https://tools.nycenet.edu/snapshot/) and uses **non-dominated
   (Pareto) sorting** to group the schools into tiers, best first;
4. optionally overlays the subway lines and bus routes crossing the searched area, with the nearest stops to your home
   and to each school;
5. shows each school's yellow school bus service: its stop-to-school route numbers, how many general-education bus
   delays and breakdowns were logged, and whether the selected grades are likely eligible for a bus or an OMNY card;
6. shows each school's average class size in every selected grade band, per program (Gen Ed, ICT, G&T, special-ed
   classes, ...), from the newest DOE class size report: homeroom classes for K and grades 1–5, core-subject classes
   (English, math, science, social studies; no AIS pull-out groups) for grades 6–8 and 9–12, which the report only
   gives by band. Bridge classes spanning several grades are left out; special-ed self-contained classes, which the
   report only gives for K–8 as a whole, get their own "K–8 combined" line. Hovering a program on a card explains it
   (ICT, G&T, SC 12:1:1, ...). Charter and District 75 schools aren't in the report;
7. shows each school's enrollment in the selected grades, in total and per grade band (the newest DOE Demographic
   Snapshot: audited October 31 register), and its school-wide number of teachers (the newest Local Law 226 school-based
   staff report, which has no per-grade split, trails the snapshot by a year and leaves out charter schools), each
   labelled with its school year.

## Quick start

Requires Python 3.12+ and [Poetry](https://python-poetry.org/).

```bash
poetry install                      # creates .venv/ in the project and installs the hash-pinned lockfile
.venv/bin/streamlit run app.py
```

The first search in a new area takes about a minute while school locations and Snapshots are downloaded; after that
everything comes from the local cache in `DataFiles/schools.db`.

**Claude credentials (optional).** The bus-eligibility rules are read from a table on the
[NYC Public Schools eligibility page](https://www.schools.nyc.gov/school-life/transportation/bus-eligibility) and turned
into machine-readable rules by Claude (`claude-opus-5-5`). The page is re-read when the server starts and once a day;
Claude is called only when the table's text has changed, and every version is kept in the `eligibility` table of
`DataFiles/schools.db`. Give the app credentials with `ant auth login` (Anthropic CLI) or by setting `ANTHROPIC_API_KEY`.
Without them, or if the call fails, the app keeps using the last parsed table, and hides eligibility if there is none.
Everything else needs no key.

## Docker

```bash
docker compose up --build           # builds from the working tree, serves http://localhost:8501
                                    # passes ANTHROPIC_API_KEY through from your shell, if set
```

or, without Compose:

```bash
docker build -t school-selection .
docker run -p 8501:8501 -v school-data:/app/DataFiles -e ANTHROPIC_API_KEY school-selection
```

The cache lives in the named volume `school-data` (shared by both commands), so it survives `docker compose down`,
`docker run --rm` and image upgrades. To start from an empty cache, run `docker volume rm school-data`. The container runs as a non-root user and reports health via Streamlit's
`/_stcore/health`.

**Released images.** Every merge to `main` that passes all checks is published as release `vN` (serial integers from
`v0`), both on GitHub Container Registry for `amd64` and `arm64` and as `docker load`-able tarballs attached to the
[GitHub Release](https://github.com/inspectorG4dget/school-selection/releases):

```bash
docker run -p 8501:8501 -v school-data:/app/DataFiles ghcr.io/inspectorg4dget/school-selection:latest   # or :vN
```

The running version is in the image label `org.opencontainers.image.version` and the `APP_VERSION` environment variable.

## Render deployment

The public site runs on [Render](https://render.com) with the native Python runtime (no Docker). The service is set up
by hand in the Render dashboard (no Blueprint); `render.yaml` at the repo root records its settings: an always-on
`standard` (2 GB) web service in Virginia that installs the lockfile with Poetry and runs
`.venv/bin/streamlit run app.py`, with a 5 GB persistent disk mounted at `/var/data`. Environment variables:

| Variable | Value |
|---|---|
| `DATA_DIR` | `/var/data`: the folder of `schools.db` (unset locally and in Docker, where it is `DataFiles/`) |
| `TZ` | `America/New_York`, so "today", the Sunday check and 04:00 match the city's data |
| `ANTHROPIC_API_KEY` | Set by hand in the Render dashboard (a GitHub secret isn't visible to Render) |
| `NYC_GEOCLIENT_KEY` | Set by hand in the Render dashboard |

Render's own auto-deploy is off: on every merge to `main`, once both test suites pass, the CI `deploy` job calls the
service's deploy hook, kept in the repository secret `RENDER_DEPLOY_HOOK_URL` (Render → service → Settings → Deploy
Hook). Render builds from this repository only when the hook is called. One-time setup: New → Web Service → this
repository, with the settings in `render.yaml` (Auto-Deploy off) and the two keys above in the Environment tab, then
copy the deploy hook URL into the GitHub secret.

**Data refresh.** Visitors can't trigger downloads of whole datasets: the app refreshes its data itself, on a background
thread started by the first page load after the server starts. It refreshes at once when the database has never been
refreshed or not in the last day, then every day at 04:00: the daily datasets (crashes, crime, class sizes, enrollment
and teachers, the speed camera dataset, the bus-eligibility page) every time, and on Sundays (and on an empty database)
also the data that otherwise never changes once cached (district and zone polygons, the school directory, MTA routes,
NYPD precincts, school-bus data, the Snapshot index and layout). Weekly runs also download whatever a search fetches per
school and isn't cached yet: every school's Snapshot for the newest year and the geocode of every school's address. So the
first search in a district doesn't wait for them; on an empty database this first pass takes a while, afterwards only new
schools, changed addresses and a new Snapshot year are fetched. After each run it clears and re-warms the app's
in-memory caches. A failed download is logged and the previous copy stays in use. To refresh by hand (it doesn't touch a
running server's in-memory caches):

```bash
.venv/bin/python refresh.py             # daily datasets
.venv/bin/python refresh.py --weekly    # and the data cached under fixed keys
```

**History.** The database keeps every version of every dataset: each copy is stored compressed with the time it was
first fetched and the last time the source still returned it, so an unchanged download adds no row and no row is ever
deleted. A database from before this scheme is converted in place the first time the app opens it.

## Using the app

**Address search.** Start typing an address at the top; suggestions come from NYC GeoSearch. Pick one to run the search.

**Sidebar filters**

| Control | Effect |
|---|---|
| School type | DOE, Charter, District 75, Transfer, Pre-K Center, Community Early-Ed (NYCEEC). DOE, Charter and Pre-K Center are on by default |
| Grades | EL (EarlyLearn, infant–toddler), 3K, Pre-K, K, 1–5, 6–8, 9–12, SE (special-education seats). A school matches if it serves *any* selected grade |
| Include neighbouring districts | Off by default. On: districts sharing an edge or vertex with yours are added to the map and the search area |
| Neighbour tolerance | How far apart (metres) two boundaries may be and still "touch"; absorbs slivers between independently drawn polygons |
| Public transit | Show subway lines and/or bus routes (both off by default). Only routes crossing your district (and the neighbouring districts, when included) are drawn; express buses only when they stop within a 15-minute walk (1200 m) of both your home and a school on the map. The 2 nearest subway stations and 2 nearest bus stops of those routes are marked around your home and each school. The first time each is switched on, the MTA's schedule files are downloaded and read (up to a minute) |
| Headline metrics | Which metrics the map tooltip lists |
| Zone layers | Show/hide the elementary, middle and high-school zone layers |

Which zones are drawn follows the grade selection: grades up to 5 use elementary zones, 6–8 middle-school zones, and
9–12 high-school zones. A zone type is skipped when the address has none (many districts have no middle-school zones).

**Map.** Your district and zone are filled; neighbours are outlined. School dots are coloured by their best tier (grey =
unranked). Hover a dot for a summary; click it to jump to its tab and open its tier.

**Tabs and tiers.** Schools are ranked separately per Snapshot report layout, because each layout measures different
things: Elementary, Middle, High School, Transfer HS, Early Childhood and District 75. K–8 schools appear in both the
Elementary and Middle tabs. Each tab has collapsible `Tier n: N schools` groups (Tier 1 open) that scroll on their own,
a type-ahead box to find a school in the tab, and an **Unranked** tab for schools without usable Snapshot data.

**School cards** show the name (⚠️ if the school only partly covers a selected grade band — hover it to see the grades
served), a 🔗 link to the Snapshot page, type, grades and address, the share of metrics above the city average, and a
scrollable table of every metric: raw value and difference from the city average (🟢 better, 🔴 worse).

**School bus** lines appear on every card and in the map tooltip, for the newest school year in the city's data:

- 🚌 the school's stop-to-school (general-education) yellow bus routes, or that none is listed. Special-education
  door-to-door routes are left out. Route paths and stops are not published, so routes are not drawn on the map;
- ⏱️ how many delays and breakdowns were logged on general-education morning and afternoon runs serving the school;
- the estimated bus eligibility of each selected grade the school serves (the grade filter stands in for your child's
  grade): *Not eligible*, *OMNY card only*, or *School bus or OMNY card*. Grades with the same result are grouped
  (e.g. `K–2`, `3–5`). The city uses walking distance; the app uses the straight-line distance from your address, so
  near a boundary (0.5, 1 or 1.5 miles) the real answer may differ. Special circumstances (medical, housing, safety)
  are not considered.

**Compare.** Tick the checkbox on up to 8 cards in a tab and press **Compare** for grouped bar charts of every metric;
⚠️ marks imputed values.

## How the ranking works

- **Metrics** are read from the Snapshot's own layout metadata: every all-students value shown as a headline number,
  survey result, 1–4 rating or described value (e.g. attendance). Demographics and subgroup splits are not ranked. All
  Snapshot metrics are higher-is-better.
- **Missing data**: within a tab, a metric missing for more than 20% of schools is dropped; remaining gaps are filled
  with the tab's median and flagged as imputed.
- **Tiers** are the successive Pareto fronts: Tier 1 holds the schools no other school beats on every metric, Tier 2
  those only beaten by Tier 1, and so on. Ranking uses raw values.
- **Order within a tier** is by the share of metrics on which the school beats the city average. Schools with no
  city-comparable metric go to *Unranked*.

With many metrics most schools are non-dominated, so Tier 1 can be large.

## Data sources

| Source | Used for |
|---|---|
| [schoolsearch.schools.nyc](https://schoolsearch.schools.nyc/) (`ws.schools.nyc/schooldata`, `maps.schools.nyc` ArcGIS services) | School directory; district, elementary, middle and high-school zone polygons |
| [NYC GeoSearch](https://geosearch.planninglabs.nyc/) | Address autocomplete and geocoding of your address and every school's address |
| [MTA GTFS static feeds](https://new.mta.info/developers) (`rrgtfsfeeds.s3.amazonaws.com`) | Subway and bus route paths, official route colours and stops |
| [NYC Open Data](https://data.cityofnewyork.us/) — Office of Pupil Transportation: Transportation Sites (`hg3c-2jsy`), Routes by Transportation Sites (`fgqh-vfzz`), Routes (`8yac-vygm`), Bus Breakdown and Delays (`ez4e-fazm`) | Which schools get stop-to-school yellow buses, their route numbers and service types, and logged delays |
| [Transportation eligibility](https://www.schools.nyc.gov/school-life/transportation/bus-eligibility) (NYC Public Schools), parsed by Claude | Grade × distance eligibility rules |
| [Class size reports](https://infohub.nyced.org/reports/government-reports/class-size-reports) (NYC Public Schools InfoHub, school-level `.xlsx`) | Average class size per school, grade or grade band, and program; the newest report is picked up daily |
| [Demographic Snapshot](https://infohub.nyced.org/reports/students-and-schools/school-quality/information-and-data-overview) (NYC Public Schools InfoHub, `.xlsx`) | Enrollment per school and grade (newest school year in the workbook); the newest workbook is picked up daily |
| [Report on school-based staff demographics](https://infohub.nyced.org/reports/government-reports/report-on-school-based-staff-demographics) (Local Law 226, InfoHub, `.xlsx`) | Number of teachers per district school; the newest yearly report is picked up daily |
| [School Quality Snapshot](https://tools.nycenet.edu/snapshot/) (`/api/v1/data/school/app/snapshot`) | Report index, metric layout and per-school values; the latest released year is detected automatically |

Private schools are not included.

## Project layout

```
app.py            Streamlit UI and orchestration (area, candidates, ranking per tab, map, cards, compare dialog)
schoolSearch.py   School directory and polygons from schoolsearch.schools.nyc
geocode.py        NYC GeoSearch geocoding and autocomplete
geometry.py       Containment, neighbour detection and zone-to-district assignment (shapely)
snapshot.py       Snapshot index, metric definitions from the layout metadata, value parsing
ranking.py        Non-dominated sorting, median imputation, city-average badge, per-tab ranking
schoolBus.py      Yellow-bus data from NYC Open Data (OPT): stop-to-school schools, their routes, logged delays
classSize.py      Class size reports from InfoHub: newest school workbook, counted classes, per-program averages
constituents.py   Enrollment per grade (Demographic Snapshot) and teacher counts (staff report) per school, from InfoHub
eligibility.py    Bus-eligibility table: fetched, parsed by Claude when it changes, stored; grade/distance lookup
transit.py        MTA subway and bus routes and stops from the GTFS feeds; route filtering and nearest stops
db.py             SQLite fetch cache (DataFiles/schools.db, or $DATA_DIR): every version of every dataset, compressed
refresh.py        Scheduled data refresh: daily and weekly re-fetches, per-school pre-fetch, the background thread, CLI
tests/            pytest suite
DataFiles/        Local cache (git-ignored; a named volume in Docker)
Dockerfile        Multi-stage image: Poetry-installed .venv, non-root user, health check
compose.yaml      One-command run with the school-data volume
render.yaml       Render web service settings, applied by hand in the dashboard (native Python runtime, disk, env vars)
.github/          CI/release workflow and Dependabot config
```

## Tests

```bash
.venv/bin/pytest            # unit tests (offline once DataFiles/testData/ holds the MTA, OPT and eligibility-page samples,
                            # fetched on first run); Claude is never called
.venv/bin/pytest -m live    # end-to-end smoke tests against the real NYC services
```

GitHub Actions (`.github/workflows/tests.yaml`) runs both suites as separate checks when a PR is opened or reopened, on
every new commit to an open PR, and again on each merge to `main`. Results appear as PR checks, in each run's summary,
and in the badge above. A third check, **Lint (flake8)**, runs `.venv/bin/flake8` (settings in `.flake8`) on PRs only:
when one is opened or reopened and on every new commit, but not on merges to `main`. Run it locally the same way.

The same workflow builds the Docker image for `amd64` and `arm64`, starts the `amd64` image and checks that it becomes
healthy and that its cache persists across containers. On `main`, once every check passes, the `release` job publishes
those exact images as the next `vN` (highest existing `vN` tag + 1, or `v0`): a GitHub Release with auto-generated notes
and the image tarballs, plus `ghcr.io/inspectorg4dget/school-selection:vN` and `:latest`. It uses the built-in
`GITHUB_TOKEN`, so no secrets are needed. New GHCR packages are private: after the first release, make it public under
the package's *Package settings → Change visibility* if anyone should be able to pull without logging in.

Dependabot (`.github/dependabot.yml`) opens weekly PRs for the base-image digest, the pinned actions and the Python
dependencies, grouping minor and patch updates per ecosystem.

## License

See [LICENSE](LICENSE).
