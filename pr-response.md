# PR Response Doc — CineLog Watchlist Feature

This document responds to @dev-lead's six review comments on the watchlist PR.
For each comment it records what I changed and *why*; Comments 4 and 5 are
design decisions and are argued in full.

---

## Comment 1 — Rename `save_to_watchlist()` → `add_to_watchlist()`

**What I did:**
Renamed the service function `save_to_watchlist()` to `add_to_watchlist()` in
`services/watchlist_service.py` and updated its one caller in
`routes/watchlist/watchlist.py` (both the `import` line and the call inside
`add_film`).

**Why:**
`CONTRIBUTING.md` documents a `verb_to_noun` naming convention
(`add_to_collection`, `remove_from_collection`, `get_collection`). `save_to_…`
breaks the pattern — the collection service uses `add_`, not `save_`, so the
watchlist should read `add_to_watchlist` for parity. Consistency here isn't
cosmetic: contributors grep for `add_to_` when they look for the "add" entry
point, and an odd verb makes the function harder to find.

**How I verified:**
Ran a project-wide search (`grep -rn "save_to_watchlist" --include="*.py"`) to
confirm there were exactly two references and that both were updated — the grep
returns nothing after the change. Re-ran the full suite (`pytest tests/ -v`) and
confirmed the app still imports (`python -c "import app"`).

---

## Comment 2 — Deduplication

**What I did:**
Added deduplication to `add_to_watchlist()`, following the exact pattern in
`add_to_collection()`:
1. A new `AlreadyInWatchlistError` exception in `services/watchlist_service.py`
   (mirroring `AlreadyInCollectionError` in the collection service).
2. A pre-insert check: query for an existing `(user_id, film_id)` entry and
   raise `AlreadyInWatchlistError` instead of silently creating a second row.
3. A DB-level `UniqueConstraint("user_id", "film_id")` on `WatchlistEntry`
   (mirroring `unique_user_film_collection`) so the invariant is enforced even
   if a future caller bypasses the service.
4. Wired the exception into the route so a duplicate returns **409 Conflict**
   (the collection route does the same), and while I was there I also caught
   `FilmNotFoundError` → **404** (previously it fell through to a 500).

**Why:**
`add_to_collection()` deduplicates at *two* layers — a service-level check that
raises a domain error and a DB `UniqueConstraint`. I matched both because they
do different jobs: the service check produces a clean 409 with a helpful
message, while the constraint is the backstop that guarantees no duplicate rows
regardless of code path. A watchlist with duplicate entries would render the
same film twice in `get_watchlist`, so this matters to the user-facing output.

**How I verified:**
Confirmed by reading `add_to_collection()` first (it looks up the film, then
queries `CollectionEntry.query.filter_by(user_id, film_id).first()` and raises
`AlreadyInCollectionError` if found). Wrote `test_add_to_watchlist_duplicate_raises`,
which asserts the second add raises and that exactly one row exists afterward.
Also exercised it manually in a throwaway app context (add twice → exception,
`count == 1`).

---

## Comment 3 — Missing test

**What I did:**
Created `tests/test_watchlist.py`, modeled on `tests/test_collection.py` (same
in-memory-app / `sample_user` / `sample_film` fixtures and assertion style). The
comment specifically asked for the equivalent of
`test_add_to_collection_nonexistent_film_raises`, so I wrote
`test_add_to_watchlist_nonexistent_film_raises`: it calls `add_to_watchlist`
with a film id that isn't in the DB and asserts `FilmNotFoundError`. Because
`CONTRIBUTING.md` asks new service functions to ship happy-path + conflict +
nonexistent tests, I added `test_add_to_watchlist_creates_entry` and
`test_add_to_watchlist_duplicate_raises` alongside it.

**Why:**
The nonexistent-id case guards the difference between a *validated* domain error
(`FilmNotFoundError`, a 404) and a raw DB integrity/foreign-key error (a 500).
The test pins the contract so a later refactor can't quietly regress it.

**How I verified:**
`pytest tests/test_watchlist.py -v` — all pass. Full suite stays green
(`pytest tests/ -v`).

---

## Comment 4 — Default visibility (`public=True`)

**My position:** Keep `public=True` as the default, and pair it with an explicit
`public` parameter so a caller can opt into a private entry.

**Reasoning (specific to CineLog):**
CineLog is described as a *community* film-tracking app, and the watchlist is the
one place in the data model where visibility is even expressed. Look at the two
entities side by side:

- `CollectionEntry` (films already watched, carrying a personal `rating`) has
  **no** `public` column at all.
- `WatchlistEntry` (films a user *wants* to watch) has `public = Boolean,
  default=True`.

That contrast is the design signal. The collection — which holds the more
sensitive data, your ratings and viewing history — isn't modeled as shareable
yet, whereas the watchlist was deliberately built with a visibility flag. In
other words the watchlist is the intended *social surface* of the app: "here's
what I'm planning to watch" is exactly the low-stakes, forward-looking signal a
community is built to share (recommendations, "watch it with me," discovery).
Defaulting it to public is what makes the community features work without every
user first hunting for a setting. A "want to watch" list is aspirational, not
private the way a medical record or even a rating (a judgment) is.

**Tradeoff acknowledged:**
The real cost is *principle of least surprise*. A user who fires
`POST /watchlist/<id>/add` may not realize the entry is visible to others, and
"public by default" is the weaker choice under a strict privacy-by-design lens —
the safe default is usually the more private one. I'm accepting that cost for
two reasons: (1) the data is genuinely low-sensitivity relative to ratings/history,
and (2) I mitigated it by adding the explicit `public` parameter
(`add_to_watchlist(..., public=False)` / `{"public": false}` in the request
body), so privacy-conscious users and the eventual UI have a first-class opt-out
per entry rather than an all-or-nothing account setting. If the product later
decides watchlists should be private-by-default, the flip is a one-line change
to the column default plus a data migration — the parameter I added means no API
change is required. If we keep public-default, the UI must show a clear
"visible to the community" affordance on the add action; I'd make that a
follow-up.

---

## Comment 5 — Sort order

**My position:** Change the default from alphabetical (`Film.title`) to
**date added, newest first** (`WatchlistEntry.date_added.desc()`), and expose an
optional `?sort=title` query param for alphabetical. I implemented this.

**Engagement with the reviewer's point:**
The reviewer's argument is *consistency* — `get_collection()` sorts
`date_added.desc()`, so the watchlist should too. I agree with the destination
but not the reasoning, and the distinction matters. Symmetry-for-its-own-sake is
a weak justification: the collection and the watchlist serve genuinely different
user tasks, and if consistency were the only argument I'd be equally free to make
the collection alphabetical. The collection is a *historical log* — "what have I
watched, and when" — where reverse-chronological order is meaningful because the
timestamp is the point. The watchlist is a *forward-looking queue* — "what should
I watch next" — where the save timestamp is a weaker signal (you might have saved
something six months ago and still want it).

So I looked for an independent reason, and there is one: a to-watch queue is most
useful when the freshest intent is on top. Alphabetical order buries a just-added
film wherever its title happens to fall, so the thing the user was most recently
excited about "disappears" into the middle of the list — which quietly hurts the
add → come-back → watch loop that a community app lives on. Newest-first keeps
the list feeling active and puts the most recent decision where the eye lands.

**What I did with the alphabetical case (the reviewer's implicit tradeoff):**
Alphabetical isn't worthless — it's the right tool for *finding a specific known
title* in a long list. Rather than discard it, I kept it reachable via
`GET /watchlist/<id>?sort=title`. That mirrors an existing codebase convention:
`routes/films.py` already takes optional `?genre=` and `?year=` query params, so
a `?sort=` param is the idiomatic way to offer both orders here. Default is
`date_added`; `?sort=title` flips to alphabetical.

**How I verified:**
`test_get_watchlist_defaults_to_newest_first` inserts two entries with
back-dated `date_added` values and asserts the default order is newest-first and
that `sort="title"` returns alphabetical order.

---

## Comment 6 — Rebase onto updated `main`

**What conflicted:**
While this PR was open, `main` merged `refactor: migrate film IDs from integer
to UUID`, which changed `models.py` in two ways: it retyped `Film.id` and
`CollectionEntry.film_id` from `Integer` to `String(36)` UUIDs, **and it removed
the `WatchlistEntry` class entirely** (the watchlist didn't exist on `main`
yet). My branch, meanwhile, still defined `WatchlistEntry` with
`film_id = db.Column(db.Integer, …)`.

When I ran `git rebase origin/main`, git stopped on two commits:

1. **`.gitignore` (add/add conflict).** `main` had merged its own `.gitignore`,
   and my "add .gitignore" commit added a different one. I resolved it by
   keeping my grouped/commented version, which is a superset of `main`'s
   entries. (In the cleaned-up history this commit is now
   `chore: organize .gitignore into commented groups`, since `main` already
   provided the file.)
2. **`models.py` (content conflict).** This is the real one. My deduplication
   commit had modified the `WatchlistEntry` class (adding a `UniqueConstraint`
   and a `film` relationship), while `main` had deleted that whole class. Git
   couldn't reconcile "modify" vs "delete," so it surfaced the class body
   between conflict markers.

**How I resolved it:**
I kept `WatchlistEntry` (the feature needs it) but adapted it to `main`'s
refactor — the one line that still referenced the old world was the foreign key:

```python
# before (my side of the conflict)
film_id = db.Column(db.Integer, db.ForeignKey("film.id"), nullable=False)
# after (resolved to match main's UUID refactor)
film_id = db.Column(db.String(36), db.ForeignKey("film.id"), nullable=False)
```

I also swept the rest of the watchlist code for stale integer assumptions:
- `services/watchlist_service.py` docstrings said `film_id (int) … pre-refactor`
  → corrected to `film_id (str): UUID of the film` (matching
  `collection_service.py`).
- `routes/watchlist/watchlist.py` request-body doc said `{ "film_id": <int> }`
  → `{ "film_id": "<uuid>" }`.

No application logic depended on the id being an integer — `db.session.get(Film,
film_id)` and the `filter_by(user_id, film_id)` dedup check are type-agnostic —
so the FK type change plus the doc sweep was the whole fix.

**How I verified no conflict remains:**
- `git status` reported no unmerged paths; `grep -n '<<<<<<<'` over the tree
  returned nothing before I continued the rebase.
- `git log --merges origin/main..HEAD` is **empty** and
  `git rev-list --min-parents=2 origin/main..HEAD` returns **0** — the branch is
  linear with no merge commits.
- Full suite green (`pytest tests/ -v`, 13 passing), and I exercised the live
  routes through Flask's test client: add → 201, duplicate → 409, unknown film →
  404, list (default + `?sort=title`), remove → 200, remove-again → 404. Every
  id in those responses is a UUID.

---

## Stretch features

- **`remove_from_watchlist(user_id, film_id)`** — added following the
  `remove_from_collection` pattern, including a new `NotInWatchlistError`
  (mirrors `NotInCollectionError`), a `DELETE /watchlist/<user_id>/remove` route,
  and two tests (`test_remove_from_watchlist_deletes_entry`,
  `test_remove_from_watchlist_not_present_raises`). Naming stays in the
  `verb_to_noun` convention.

- **Second test (my choice of edge case):** `test_two_users_can_watchlist_same_film`,
  in its own dedicated commit (`test: add per-user scoping edge-case test for
  watchlist`) — separate from the Comment 3 `test:` commit.
  I chose this because the dedup work in Comment 2 is scoped on the *pair*
  `(user_id, film_id)`, not on `film_id` alone — and that's easy to get subtly
  wrong (a naive "is this film already on a watchlist?" check would block the
  second user). The test proves two different users can each watchlist the same
  film and that the constraint doesn't leak across users. It's the failure mode a
  reviewer would actually worry about after seeing a uniqueness constraint go in.

- **Visibility toggle:** added a `public` parameter to `add_to_watchlist()` and
  the `/add` endpoint (`{"public": false}`), validated as a boolean, defaulting
  to `True`. See Comment 4 for the reasoning; tested by
  `test_add_to_watchlist_defaults_to_public` and
  `test_add_to_watchlist_respects_explicit_private`.

---

## Rewritten commit history (Milestone 4)

After addressing every comment I rebased the branch interactively
(`git rebase -i origin/main`) into clean, conventional, one-change-per-commit
history. The messy original commit
(`added watchlist model and endpoint fixed a bug more changes`) was reworded,
and the commit that had ballooned during the rebase — it was introducing the
`WatchlistEntry` model *and* the dedup logic — was split into a model-restore
commit and a dedup commit.

**Screenshot** (`docs/git-log.png`):

![git log --oneline of the rewritten feature/watchlist history](docs/git-log.png)

Same output as text:

```
3cd0bfa docs: add pr-response.md with review responses and design decisions
72a2e2a docs: correct watchlist film_id docstrings to UUID after refactor
b0298f6 feat: default watchlist sort to date added with optional sort param
7ca5da8 feat: support explicit public visibility flag in add_to_watchlist
3d1a04a feat: add remove_from_watchlist endpoint and service function
1a94152 test: add per-user scoping edge-case test for watchlist
1548614 test: add add_to_watchlist tests (happy path, duplicate, nonexistent film)
69b77dc fix: add deduplication check to prevent duplicate watchlist entries
f32ca55 fix: restore WatchlistEntry model with UUID film_id after main rebase
3734943 fix: rename save_to_watchlist to add_to_watchlist per naming convention
1420978 chore: organize .gitignore into commented groups
8067434 refactor: use db.session.get for film retrieval in services
f40f90c feat: add watchlist service and endpoint
```

(This doc's own commit is the top line; a commit can't record its own final
hash, so the `3cd0bfa` shown here is from the pass that rendered the screenshot —
the `--force-with-lease` push carries the final value. Subjects, order, and count
are final: 13 commits, all conventional, no merges. Note the two separate
`test:` commits — the required Comment 3 tests, and the extra per-user-scoping
edge case as its own commit.)

Every commit uses a conventional prefix (`feat`/`fix`/`test`/`docs`/`refactor`/
`chore`), represents one logical change, and there are **no merge commits**
(`git log --merges origin/main..HEAD` is empty).

---

## PR Description

*(Also posted as the GitHub PR description.)*

### What this feature does
Adds a **watchlist** to CineLog — the list of films a user wants to watch, kept
separate from their collection (films already watched). Users can add a film to
their watchlist, list it, and remove a film from it, over a small REST API:

| Method & path | Purpose |
|---|---|
| `POST /watchlist/<user_id>/add` | Add a film. Body: `{"film_id": "<uuid>", "public": true}` (`public` optional, default `true`). |
| `GET /watchlist/<user_id>` | List the watchlist. Optional `?sort=title` for alphabetical; default is newest-added first. |
| `DELETE /watchlist/<user_id>/remove` | Remove a film. Body: `{"film_id": "<uuid>"}`. |

Adds are deduplicated per `(user_id, film_id)` at both the service layer (a
clean `409` via `AlreadyInWatchlistError`) and the database (a
`UniqueConstraint`). Unknown film ids return `404`; the same film may live on
different users' watchlists.

### Design decisions made
1. **Visibility default (`public=True`).** Watchlist entries default to public
   because CineLog is a community app and the "want to watch" list is its
   natural social-discovery surface (the collection, which holds ratings, has no
   visibility flag at all). The tradeoff — least-surprise/privacy — is mitigated
   by an explicit `public` parameter so callers can opt into a private entry.
   Full reasoning in **Comment 4** above.
2. **Sort order (default: date added, newest first; `?sort=title` for
   alphabetical).** A watchlist is a forward-looking queue, so the freshest
   intent belongs on top; alphabetical is kept reachable for finding a known
   title, exposed as a query param that mirrors the existing `?genre`/`?year`
   params on the films endpoint. Full reasoning in **Comment 5** above.

### How to manually test
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py            # serves http://127.0.0.1:5000 (no frontend; 404 at / is expected)
```
There is no film-creation endpoint, so seed a user and a film first (in a second
shell, with the venv active):
```bash
python - <<'PY'
from app import create_app, db
from models import User, Film
app = create_app()
with app.app_context():
    u = User(username="ada", email="ada@example.com")
    f = Film(title="Paddington 2", year=2017, genre="Comedy")
    db.session.add_all([u, f]); db.session.commit()
    print("USER_ID =", u.id)
    print("FILM_ID =", f.id)
PY
```
Then exercise the API (substitute the printed ids):
```bash
# add (defaults to public=true) -> 201
curl -X POST localhost:5000/watchlist/$USER_ID/add \
  -H 'Content-Type: application/json' -d "{\"film_id\": \"$FILM_ID\"}"

# add the same film again -> 409 (deduplication)
curl -i -X POST localhost:5000/watchlist/$USER_ID/add \
  -H 'Content-Type: application/json' -d "{\"film_id\": \"$FILM_ID\"}"

# add an unknown film -> 404
curl -i -X POST localhost:5000/watchlist/$USER_ID/add \
  -H 'Content-Type: application/json' -d '{"film_id": "does-not-exist"}'

# add a private entry -> 201 with "public": false
curl -X POST localhost:5000/watchlist/$USER_ID/add \
  -H 'Content-Type: application/json' -d "{\"film_id\": \"$FILM_ID\", \"public\": false}"

# list (newest first by default) / alphabetical
curl localhost:5000/watchlist/$USER_ID
curl "localhost:5000/watchlist/$USER_ID?sort=title"

# remove -> 200, then remove again -> 404
curl -X DELETE localhost:5000/watchlist/$USER_ID/remove \
  -H 'Content-Type: application/json' -d "{\"film_id\": \"$FILM_ID\"}"
```
Or just run the automated suite, which covers all of the above:
`pytest tests/ -v` (13 tests).

---

## AI Usage

I used an AI assistant (Claude) at several points, always keeping the reasoning
and the design calls my own:

- **Codebase orientation.** Before reading the review comments I had the AI
  summarize `models.py`, `services/collection_service.py`, and
  `tests/test_collection.py` — what each function does and returns. I verified
  each summary against the source (e.g. confirming `add_to_collection` raises
  `AlreadyInCollectionError` on a duplicate and that `CollectionEntry` carries
  the `UniqueConstraint`) before relying on it, and used that as the template
  for the watchlist equivalents.
- **Pattern check for deduplication (Comment 2).** I asked what
  `add_to_collection`'s duplicate check returns/raises, then wrote the
  `add_to_watchlist` version myself, matching the two-layer approach
  (service check + DB constraint).
- **Stress-testing the design arguments (Comments 4 & 5).** After drafting both
  positions I asked the AI to argue the *opposite* side — "what would a careful
  reviewer say against this?" For Comment 4 it raised privacy-by-default /
  principle-of-least-surprise, which I hadn't stated explicitly; I kept my
  public-default position but added the tradeoff paragraph and leaned on the
  explicit `public` opt-out as the mitigation. For Comment 5 it pushed back that
  "different task" was hand-wavy, so I made the concrete argument that
  alphabetical order *buries* newly-added films and hurts the add→watch loop, and
  I kept alphabetical reachable via `?sort=`. The conclusions and the
  CineLog-specific reasoning (the collection-has-no-visibility-flag observation,
  the queue-vs-log framing) are mine; the AI only surfaced counterarguments to
  test them against.
- **Hygiene.** I had the AI double-check that every commit message matched the
  Conventional Commits prefixes in `CONTRIBUTING.md` and flag any commit that
  bundled more than one logical change — which is what prompted splitting the
  model-restore commit out of the deduplication commit.
