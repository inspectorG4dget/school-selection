# NYC School Selection

[![Tests](https://github.com/inspectorG4dget/school-selection/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/inspectorG4dget/school-selection/actions/workflows/tests.yml)

A Streamlit app that finds the NYC public and charter schools around an address and sorts them into quality tiers using
the city's School Quality Snapshot data.

Enter an address and the app:

1. draws your school district, your school zone(s) and (optionally) the neighbouring districts and zones on a map;
2. lists every school of the selected types and grades located in that area;
3. fetches each school's [School Quality Snapshot](https://tools.nycenet.edu/snapshot/) and uses **non-dominated
   (Pareto) sorting** to group the schools into tiers, best first.

## Quick start

Requires Python 3.12+ and [Poetry](https://python-poetry.org/).

```bash
poetry install                      # creates .venv/ in the project and installs the hash-pinned lockfile
.venv/bin/streamlit run app.py
```

No API keys are needed. The first search in a new area takes about a minute while school locations and Snapshots are
downloaded; after that everything comes from the local cache in `DataFiles/schools.db`.

## Using the app

**Address search.** Start typing an address at the top; suggestions come from NYC GeoSearch. Pick one to run the search.

**Sidebar filters**

| Control | Effect |
|---|---|
| School type | DOE, Charter, District 75, Transfer, Pre-K Center, Community Early-Ed (NYCEEC). DOE, Charter and Pre-K Center are on by default |
| Grades | EL (EarlyLearn, infant–toddler), 3K, Pre-K, K, 1–5, 6–8, 9–12, SE (special-education seats). A school matches if it serves *any* selected grade |
| Include neighbouring districts | Off by default. On: districts sharing an edge or vertex with yours are added to the map and the search area |
| Neighbour tolerance | How far apart (metres) two boundaries may be and still "touch"; absorbs slivers between independently drawn polygons |
| Headline metrics | Which metrics the map tooltip lists |
| Zone layers | Show/hide the elementary, middle and high-school zone layers |
| Refresh data | Clears the local cache so everything is re-downloaded on demand |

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
db.py             SQLite fetch cache (DataFiles/schools.db)
tests/            pytest suite
DataFiles/        Local cache (git-ignored)
```

## Tests

```bash
.venv/bin/pytest            # unit tests (offline)
.venv/bin/pytest -m live    # end-to-end smoke tests against the real NYC services
```

GitHub Actions (`.github/workflows/tests.yml`) runs both suites as separate checks when a PR is opened or reopened, on
every new commit to an open PR, and again on each merge to `main`. Results appear as PR checks, in each run's summary,
and in the badge above.

## License

See [LICENSE](LICENSE).
