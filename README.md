# Life OS

A private, self-hosted daily check-in and colour-coded habit calendar for one person or a whole family. It is not a to-do app: you log your day once or twice in under a minute, and the app turns those entries into a calendar heatmap so patterns and slippage are easy to see.

Self-hosted and deliberately small: Python (FastAPI + stdlib SQLite), plain HTML/CSS/vanilla JS with no build step, no frameworks, no CDN and no ORM. It is meant to sit behind [Tailscale](https://tailscale.com/) on a tiny personal server and be added to your phone's home screen as a PWA.

## Features

- **Today / check-in** — sections and controls are generated from your items config; one-thumb controls for time, bool, checklist, meal levels, choice, 1–5 scale and free text.
- **Fast autosave** — changes are debounced and saved with `PUT`; failed saves queue locally and retry when back online, with a subtle Saved / Saving / Offline indicator.
- **Close day** — a night check-in closes the day: scored items you left untouched are marked missed. Days can be reopened, and values can still be edited after closing.
- **In progress today** — for today's open day the overall chip shows `In progress`; checklists that are not complete yet show a neutral `pending` status instead of red, while explicit misses (a false bool, a late time, too many points) still count.
- **Weekends** — `weekend_days` marks selected weekdays as weekend. Items can be switched off (`"weekend": "off"`) or given overridden rules/targets, and off items are shown in a muted "Not expected today" row rather than scored.
- **Day types** — each day can override its type: `work` (Working day), `first_half_off` (First half off), `second_half_off` (Second half off) or `off` (Day off). Half days, days off and working weekends are scored against matching targets, configurable per item via `day_types` overrides.
- **Weekly targets** — a `bool` item can set `"weekly_target": N` (e.g. workout 4 times a week). Weeks run Monday–Sunday; the first `7 − N` misses are neutral `rest` days (never red and excluded from the overall score) and any later miss is red. Today shows progress such as "2 of 4 this week", and the Close-day sheet warns when untouched weekly items will count as rest days.
- **Checklist day off** — a `checklist` item can optionally enable a per-day toggle with `"day_off": {"label": "Day off"}`. Turning it on marks that date as a neutral `rest` (ticks kept, excluded from overall/completion, never red/pending); the Close-day sheet, calendar, habit strip and Insights respect it.
- **Temporary items** — `active_from` / `active_to` limit an item to a date range.
- **Calendar** — month heatmap of the overall score, item selector (`Overall` plus each scored item), and a compact habit strip for recent history.
- **Insights** — last 7 / 30 days, per-item completion percentage over days with a real score, logged-days count, and a small inline-SVG trend chart for scale items (stress / energy / mood when present in your config).
- **PWA / offline** — web manifest, icons and a service worker (stale-while-revalidate for the app shell, network-first for `/api`).
- **Dark and light themes** — dark by default, light via `prefers-color-scheme`.
- **Data-driven** — item definitions, thresholds and weekend behaviour live in a JSON config; scores are computed on read, so editing thresholds applies retroactively.
- **Multiple family members (optional)** — a `users.json` file gives each person their own items list and private log, protected by a 4-digit PIN and a long-lived browser session. Without `users.json` the app stays in simple single-user mode.

## Screenshots

| Today | Calendar | Insights |
|---|---|---|
| ![Today check-in](docs/screenshots/today.png) | ![Calendar heatmap](docs/screenshots/calendar.png) | ![Insights](docs/screenshots/insights.png) |

Screenshots use the generic example config and seeded demo data.

## Quick start

Requirements: Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync

# Optional: seed a demo database with fake history ending today
uv run python scripts/seed_demo.py --db data/demo.db --days 75

# Run the app
uv run uvicorn app.main:app --port 8300
```

Open <http://127.0.0.1:8300>. With no personal config present the app uses `config/items.example.json`. To make it yours, copy the example and edit it:

```bash
cp config/items.example.json config/items.json
```

`config/items.json` is gitignored. The seed script also reads whichever config is active (see `LIFEOS_ITEMS` below) and occasionally exercises the checklist `day_off` toggle when configured.

To try multi-user mode, copy the generic users example and add one items file per person (all gitignored):

```bash
cp config/users.example.json config/users.json
# edit config/users.json: ids/names and "items" paths relative to config/
cp config/items.example.json config/items-alex.json
```

Run the tests (they use the example config, never a personal one):

```bash
uv run pytest -q
```

## Multi-user mode

Multi-user mode is enabled when a users file exists:

1. `LIFEOS_USERS` environment variable (path to a JSON file), if set
2. `config/users.json`, if it exists (private, gitignored)

With no users file, Life OS runs in **single-user mode** exactly as before (no picker, no PIN, `LIFEOS_ITEMS` config resolution, all rows belong to the implicit user id `default`). `LIFEOS_TZ` is always global.

### `users.json`

```json
{
  "users": [
    { "id": "alex", "name": "Alex", "items": "items-alex.json" },
    { "id": "sam", "name": "Sam", "items": "items-sam.json" }
  ]
}
```

- `id` must match lowercase `[a-z0-9_-]+` and be unique.
- `name` is the display name shown on the picker and header (non-empty).
- `items` is resolved relative to the directory of `users.json` and uses the same format as the items config below (including `weekend_days`).
- A missing or invalid items file (or malformed `users.json`) fails clearly at startup / config load rather than falling back silently.

### PINs, lockout and sessions

- PINs are exactly 4 digits (`0000`–`9999`). The first successful `POST /api/session` for a user with no PIN sets it; later calls verify it.
- PINs are stored only in the SQLite DB: PBKDF2-HMAC-SHA256, 200,000 iterations, random 16-byte salt per PIN, compared in constant time. No PIN or token is ever logged or returned by `/api/users`.
- **Lockout:** 5 consecutive wrong PINs for a user lock that user for 15 minutes. While locked, `POST /api/session` returns HTTP `423` with `{"detail": "...", "retry_after_seconds": <seconds>}` (not even the correct PIN is accepted until the lock expires). A successful sign-in resets the failure counter; other users are unaffected.
- **Sessions:** the token is 32 random bytes (`secrets.token_urlsafe(32)`); only its SHA-256 hash is stored in `sessions`. Sessions do not expire, but can be deleted with `DELETE /api/session` (switch user) or `reset_pin.py`.
- **Forgotten PIN:** on the server, run

  ```bash
  uv run python scripts/reset_pin.py --user alex
  ```

  This deletes that user's PIN, lockout/failure counter and all of their sessions so they can set a new PIN on next sign-in. It prints only a confirmation.

### Protected API in multi mode

In multi-user mode `GET /api/config`, `GET`/`PUT /api/day/{date}` and `GET /api/range` require `Authorization: Bearer <token>` (401 without a valid token) and are scoped to that user: config comes from that user's items file and days come only from that user's rows. `/api/health`, `/api/users` and `POST /api/session` stay public.

### Storage migration

The `days` table uses a composite primary key `(user_id, date)`. Existing v1 single-user databases (date primary key, with or without the `closed` column) are migrated automatically on startup in a single transaction, preserving every row, value, timestamp and closed flag; the migration is idempotent. Migrated rows get:

1. `LIFEOS_MIGRATE_USER` if set, else
2. the first user's id in `users.json`, else
3. `default` (single-user mode).

### Demo data for several users

```bash
# With users.json active: seeds every configured user from their own items file
uv run python scripts/seed_demo.py --db data/demo.db --days 75

# Seed only one user (leaves other users' rows untouched)
uv run python scripts/seed_demo.py --db data/demo.db --days 75 --user alex
```

In single-user mode `--user` tags the seeded rows with that user id instead of `default` (handy for testing). The seeder also gives a few past days explicit day types with matching values (one working Saturday plus `first_half_off`, `second_half_off` and `off` weekdays when the date range allows).

## Configuration reference

In single-user mode the active items config is resolved in this order:

1. `LIFEOS_ITEMS` environment variable (path to a JSON file), if set
2. `config/items.json`, if it exists (personal config, not committed)
3. `config/items.example.json`

In multi-user mode each person's items file is specified in `users.json` and resolved relative to that file instead (see [Multi-user mode](#multi-user-mode)).

The file is a JSON object with two required top-level keys and one optional flag:

```json
{
  "weekend_days": ["sat", "sun"],
  "show_day_type": true,
  "items": [ /* item definitions in display order */ ]
}
```

| Top-level key | Description |
|---|---|
| `items` | List of item definitions in display order. |
| `weekend_days` | List of weekday codes (`mon` … `sun`) that default to a day off. |
| `show_day_type` | Optional boolean, default `true`. Set `false` for someone who does not work (or otherwise doesn't need the per-day day-type picker): the web app then hides the "Day type" control on Today, the calendar's changed-day-type markers/legend wording and day-type wording in labels for that person's config. It is purely a display flag — scoring is unchanged (weekend defaults and `weekend` overrides still apply, and `PUT /api/day/{date}` still accepts `day_type`). Must be a JSON boolean if present. Each person's items file in multi-user mode can set it independently. |

### Item fields

| Field | Description |
|---|---|
| `id` | Unique lowercase snake_case identifier. Used as the key in stored values and scores. |
| `label` | Display label. |
| `section` | `morning`, `day`, `evening` or `reflection`. Items are shown in config order within their section. |
| `type` | `time`, `bool`, `checklist`, `meal_levels`, `choice`, `scale` or `text`. |
| `options` | For `checklist` and `choice`: `[{"id": "low", "label": "Low"}, ...]`. Option ids are lowercase snake_case (underscores allowed, no spaces). |
| `meals` / `levels` | For `meal_levels`: lists of `{ "id", "label" }` entries. |
| `min` / `max` | For `scale` (default 1–5); optional `low_label` / `high_label` hints. |
| `target` / `note` | Optional display hints (for example a time target shown next to a time control). |
| `rule` | Scoring rule object, interpreted by kind (see below). |
| `active_from` / `active_to` | Optional ISO dates (`YYYY-MM-DD`). The item only counts inside the inclusive range; outside it its status is `inactive`. |
| `scored` | Boolean, default `true`. Set `false` to track a value (for example a scale or note) without including it in scores or the overall score. |
| `weekend` | Optional legacy day-off override: either `"off"` (not expected on a day off; never scored or red, though a value may still be logged and stored) or an object of overrides shallow-merged over the item, e.g. `{"target": "08:30", "rule": {...}}`. Applied when the effective day type is `off` (unless `day_types.off` is set) and reused by `"weekend"` day-type overrides. |
| `day_types` | Optional map of day type id → override. Override is an object shallow-merged over the item (same as `weekend`), `"off"` (not expected → status `off`), or `"weekend"` (reuse this item's `weekend` value; no-op if it has none). Unknown type ids or override strings fail clearly at config load. |
| `weekly_target` | Optional integer `1`–`6` on `bool` items only (anything else — wrong type, out of range, or on a non-bool item — fails at config load). The item is expected to be done that many times in a Monday–Sunday week; see [Weekly targets](#weekly-targets). |
| `day_off` | Optional `{"label": "Day off"}` on `checklist` items only. The label is a non-empty string shown on the per-day toggle; any other shape or use on another type fails at config load. Checklist option ids may not be `day_off` (reserved for the toggle). See [Checklist day off](#checklist-day-off). |

The weekend rule is evaluated against the **logged date**: if `bedtime` is logged on a Saturday or Sunday, its day-off override applies (covering Friday and Saturday nights).

### Day types

Fixed type ids (built into the backend, same for all users; `GET /api/config` returns them as `day_types` in this order):

| id | label |
|---|---|
| `work` | Working day |
| `first_half_off` | First half off |
| `second_half_off` | Second half off |
| `off` | Day off |

- **Effective type** of a date = the stored explicit type, else the default: `off` on configured `weekend_days`, `work` otherwise. A weekend explicitly set to `work` is scored with weekday rules.
- **Lookup** for effective type `T`: `item.day_types[T]` if present; else if `T == "off"`, legacy `item.weekend` if present; else the plain item. This means existing configs with only `weekend` keep working unchanged.
- **Storage/API:** `days.day_type` (nullable; null = default; migrated with `ALTER TABLE`). `PUT /api/day/{date}` accepts `"day_type": "<id>" | null` alone or alongside `values`/`closed`; null resets to default. Unknown ids return `400`. Changing the type never alters stored values or the closed flag; scores are recomputed on read immediately, including on closed and past days.
- Day and range responses include `day_type` (effective) and `day_type_set` (whether an explicit type is stored). A row with only a `day_type` (no values, not closed) counts as **not logged**, but is kept — clearing the last value or reopening the day does not delete a row whose type is set.

### Weekly targets

A `bool` item with `"weekly_target": N` is tracked across the Monday–Sunday week containing the scored date:

- **Allowed rest days per week** = `7 − N` (for `weekly_target: 4`, up to 3 misses are rests).
- A **miss** is a stored `false`, or an untouched (missing/empty) item on a **closed** day. Open untouched days are neither done nor missed (missing ≠ failed). Days outside the item's `active_from`/`active_to` range or where the item is `off` for that day type are ignored entirely.
- Scoring a date depends only on that week's days **up to and including that date**, in date order: done → `green` (1.0); a miss → `rest` (score `null`) while the number of misses up to that date is ≤ the allowed rest days, otherwise `red` (0.0). So the 4th miss of a 4-target week is red (and every later miss too), while done is always green even after earlier red misses.
- `rest` is excluded from the overall mean and completion percentages (like `pending`/`off`/`inactive`). Weeks start on Monday: Sunday → Monday and New Year boundaries reset the miss count. Ranges score each day using the week's earlier days even when the range starts midweek.
- Items **without** `weekly_target` are scored exactly as before, including a `false` bool being red immediately.
- **API:** `GET`/`PUT /api/day/{date}` includes `"weekly": { item_id: {"done", "target", "rests_left"} }` summarising that week up to and including the date (`{}` when the config has no weekly-target items). `rests_left = max(0, allowed_rest − misses)`.
- **Frontend:** the item hint shows progress (e.g. "2 of 4 this week"); `rest` uses the neutral blue-grey `pending` colour and the accessible label "Rest day" (never red). The bool control's third state shows as a rest when its status is `rest`. The Close-day sheet separates untouched weekly items with `rests_left ≥ 1` from missed items and says they will count as a rest day. When an earlier day in a week changes, cached later-day colours for that week are invalidated.

### Checklist day off

A `checklist` item with `"day_off": { "label": "Day off" }` gets a small per-day toggle in its header row:

- **Storage:** the stored checklist value keeps its ticks and carries `"day_off": true`, e.g. `{"stretch": true, "strengthen": false, "day_off": true}`. Turning it off removes the `day_off` key; if no keys remain the value becomes `null` (not logged). It applies only to that date and goes through the normal values save/offline queue paths.
- **Scoring:** `day_off: true` on an item with the setting → status `rest` (score `null`) on open, today and closed days, whatever is ticked; it is excluded from overall and completion, and is never `red` or `pending`. The key is ignored on checklist items without the setting. Turning it off restores normal checklist scoring; `{"day_off": false}` or `{}` with no ticks scores normally (red on a closed day).
- **Frontend:** the toggle is at least 44px to tap; while on, chips are dimmed and disabled, existing ticks are kept, the count is replaced by the configured label, and the item's dot is neutral blue-grey. Section **All done** skips the item while on and neither sets nor clears the toggle. The Close-day sheet does not list it while on. Calendar, habit strip and Insights treat it as `rest`, with the configured label (e.g. "Day off") in accessible wording. Items without the setting are unchanged. The UI only shows the configured label.
- **Config validation:** `day_off` must be an object with only a non-empty string `label`, `type` must be `checklist`, and no option may use the reserved id `day_off`.

### Value shapes

| Type | Stored value |
|---|---|
| `time` | `"HH:MM"` in 24-hour format |
| `bool` | `true` or `false` (an unset bool has no key) |
| `checklist` | `{ option_id: true | false }` — partial ticks are valid values, unset options count as not done; optionally `"day_off": true` on items with the `day_off` setting |
| `meal_levels` | `{ meal_id: level_id }` — missing meals count as 0 points |
| `choice` | option id string |
| `scale` | integer between `min` and `max` |
| `text` | string |

### Rule kinds

| Kind | Fields | Behaviour |
|---|---|---|
| `time_max` | `green_max`, `yellow_max`, optional `wrap_before` | Time at or before `green_max` → green; at or before `yellow_max` → yellow; later → red. With `wrap_before` (e.g. `"12:00"`), clock times before that boundary are treated as after midnight (+24 h), so `00:15` sorts after `23:45`. |
| `time_range` | `green`: `[["HH:MM", "HH:MM"], ...]`, `yellow`: same shape | Green if the time is inside any green window; else yellow if inside any yellow window; else red. |
| `checklist_count` | `green_min`, `yellow_min` | Counts ticked options: `>= green_min` green; `>= yellow_min` yellow; otherwise red. |
| `bool` | `"true"` / `"false"` status names (usually green / red) | Maps true to the `"true"` status and false to the `"false"` status. |
| `points_sum` | `level_points`: `{ level_id: points }`, `green_max`, `yellow_max` | Sums points for the levels present across meals: `<= green_max` green; `<= yellow_max` yellow; else red. |
| `choice` | `green`, `yellow`, `red`: arrays of option ids | Maps the chosen option id to its status. |
| `unscored` | — | Used with `"scored": false`; value is tracked but never scored. |

### Scoring rules

- Item statuses: `green` (1.0), `yellow` (0.5), `red` (0.0), `none` (no value), `inactive` (outside active range), `off` (not expected on that date / day type), `rest` (a weekly-target miss within the week's allowed rest days, or a checklist with day off on that date; score `null`), and `pending` (today-open incomplete checklist; score `null`).
- **Missing is not failed**: on an open day an item with no value is `none`, never red. A day with no entry is unlogged.
- **Overall** = mean of real item scores (`green`/`yellow`/`red`) of scored, active, non-off items. `>= 0.8` green, `>= 0.55` yellow, else red. With fewer than 3 real scores there is no numeric overall score (`score: null`). `rest`, `pending`, `off`, `inactive` and `none` are excluded.
- **Closed day**: every scored, active item with no value becomes a miss (`red`, except a weekly-target item whose miss is still within its allowed rest days → `rest`, and a checklist marked day off → `rest`). Off and inactive items stay `off` / `inactive` and are excluded.
- **Today (open)**: overall status is `in_progress` (with the computed score when it exists). Checklist items whose computed status would be red or yellow become `pending` with score `null` and are excluded from the overall mean; explicit values of other types keep their real status. A checklist marked day off stays `rest`, never `pending`.
- **Weekend off items** are never counted, never pending and never red, even on a closed day.
- **Reopen** (`closed: false`) restores open-day scoring but keeps stored values.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LIFEOS_DB` | `data/lifeos.db` | Path to the SQLite database. Parent directories are created automatically. |
| `LIFEOS_ITEMS` | — | Path to an items config JSON file (single-user mode). Overrides `config/items.json` and the example fallback. |
| `LIFEOS_TZ` | `Asia/Karachi` | IANA timezone used to decide the server's "today" (via `zoneinfo`). |
| `LIFEOS_USERS` | — | Path to a `users.json` users file. When set (or when `config/users.json` exists), multi-user mode is enabled. |
| `LIFEOS_MIGRATE_USER` | — | User id to assign to existing rows when migrating a v1 database to v2. Overrides the first user in `users.json` / `default`.

## API summary

All responses are JSON. Dates are `YYYY-MM-DD`; invalid dates and unknown item ids return `400`. In multi-user mode the day/config/range endpoints require `Authorization: Bearer <token>`.

| Endpoint | Description |
|---|---|
| `GET /api/health` | `{"ok": true}` — always public. |
| `GET /api/users` | Public: `{"mode": "single" | "multi", "users": [{"id", "name", "has_pin"}]}`. Single mode has `users: []`. Never exposes PIN/salt/hash. |
| `POST /api/session` | Multi mode, public. Body `{"user_id", "pin"}` (4-digit string). First call for a user with no PIN sets it; otherwise verifies it. Returns `{"token", "user": {"id", "name"}}`. `400` bad format, `401` wrong PIN, `404` unknown user, `423` locked with `retry_after_seconds`. |
| `GET /api/session` | Bearer: current `{"user": {"id", "name"}}`. |
| `DELETE /api/session` | Bearer: removes the current session token (switch user) → `{"ok": true}`. |
| `GET /api/config` | `{"items": [...], "weekend_days": [...], "day_types": [{"id", "label"}], "show_day_type": true}` — all item definitions, weekend codes, fixed day types in order, and the per-config `show_day_type` display flag (`true` when absent). Uses the signed-in user's items file in multi mode. |
| `GET /api/day/{date}` | `{"date", "values", "scores", "overall", "updated_at", "closed", "day_type", "day_type_set", "weekly"}`. Unlogged day: `values: {}`, scores `none`, `updated_at: null`, `closed: false`; `day_type` is the effective type and `day_type_set` is whether an explicit type is stored; `weekly` maps each weekly-target item to `{"done", "target", "rests_left"}` for that week up to and including `date` (`{}` if none). |
| `PUT /api/day/{date}` | Body `{"values": {...}}`, `{"closed": true | false}` and/or `{"day_type": "<id>" | null}`. `values` merges per item (keys overwrite; `null` deletes a key). Closing a day with no row creates it; closing does not require values. `day_type: null` resets to the date default; changing it never alters `values`/`closed` and rescores immediately. Returns the same shape as GET. |
| `GET /api/range?from=YYYY-MM-DD&to=YYYY-MM-DD` | `{"days": [{"date", "logged", "closed", "day_type", "day_type_set", "overall", "scores", "values"}, ...]}` — one entry per date inclusive, maximum 400 days. A row with only an explicit `day_type` reports `logged: false` but keeps `day_type_set: true`. Each day's item scores include weekly-target scoring using that week's earlier stored days, even when `from` starts midweek. |

Scores are computed on read from the stored values, current config and date context (closed / today / effective day type / weekly-target days earlier in the same Monday–Sunday week), so no re-scoring is needed after a threshold, day-type or weekly-target change.

## Deployment notes

Life OS is designed for a very small server (1 CPU, ~512 MB RAM is plenty). Run it with `uvicorn` against a persistent SQLite file and keep it reachable only from your Tailscale network.

Example systemd unit:

```ini
[Unit]
Description=Life OS
After=network.target

[Service]
User=lifeos
WorkingDirectory=/opt/life-os
Environment=LIFEOS_DB=/var/lib/life-os/lifeos.db
Environment=LIFEOS_TZ=Asia/Karachi
ExecStart=/opt/life-os/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8300
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Expose it over Tailscale Serve only:

```bash
tailscale serve --bg 8300
```

Notes:

- **Must not be exposed publicly.** Bind uvicorn to `127.0.0.1` and use `tailscale serve` (or an equivalent private overlay) for remote access. Do **not** expose the port publicly or port-forward it from your router. Single-user mode has no built-in authentication; multi-user mode's 4-digit PIN + bearer session is a convenience lock for a shared family tablet/browser, not a substitute for keeping the service on your private tailnet.
- `tailscale serve` provides HTTPS on your tailnet; add the site to your phone's home screen for the full-screen PWA experience.
- Multi-user secrets live outside git: `config/users.json`, per-person `items-*.json` files, the SQLite database (PINs/sessions are stored in the DB), and `LIFEOS_USERS`. Use `LIFEOS_USERS=/etc/lifeos/users.json` (or similar) in your systemd unit if you keep them outside the repo.
- **PIN reset:** `uv run python scripts/reset_pin.py --user alex` (set `LIFEOS_DB` if the DB is not at the default path). It removes the PIN, lockout counter and all sessions for that user only.
- Back up the SQLite database file (with WAL mode, use `sqlite3 lifeos.db ".backup 'backup.db'"` or stop the service briefly). `data/` is gitignored.
- The service worker caches the app shell with stale-while-revalidate and `/api` responses network-first; all static responses also send `Cache-Control: no-cache` for easy iteration.

## Project layout

```
app/                    FastAPI app, storage, scoring, config/users loading, PIN auth
config/items.example.json  generic example routine (public)
config/users.example.json  generic Alex/Sam users example (public)
config/items.json       personal config (gitignored)
config/users.json       personal users config (gitignored)
config/items-*.json     personal per-person items files (gitignored)
scripts/seed_demo.py    generic demo data seeder (single or multi user, --user)
scripts/reset_pin.py    delete a user's PIN, lockout counter and sessions
web/                    static PWA frontend (no build step)
tests/                  pytest suite (uses the example config; includes multi-user tests)
docs/screenshots/       README screenshots
pyproject.toml          uv project + dependencies
```
