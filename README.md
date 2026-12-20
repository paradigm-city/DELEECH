# DELEECH

Anti-leecher plugin for **Nicotine+**.

DELEECH watches users when they queue uploads, checks whether they expose a minimum number of public shares, warns users who fall below the configured threshold, tracks repeated offenses in a local SQLite database, and can automatically ban and unban repeat offenders.

DELEECH is an extension of the Leech Detector plugin.

This README is based on the current code in `DELEECH/__init__.py` and `DELEECH/PLUGININFO`.

---

## Why this exists

Sharing is the foundation, not an optional extra.
A file-sharing network survives only when enough users actually share.

Risk should not be one-sided.
Uploaders bear the bandwidth load, availability burden, and often the greater exposure. It is reasonable to expect downloaders to contribute in return.

Fairness needs enforcement.
Without consequences, “share if you feel like it” quickly becomes “take without giving back.” DELEECH exists to promote this kind of reciprocity.

The goal is not punishment. The goal is to protect the people who keep the network alive, discourage exploitative behavior, and preserve a culture of mutual exchange.

## What it does

The plugin hooks into Nicotine+ upload and user-stat notifications and applies a simple enforcement workflow:

1. A user queues an upload.
2. DELEECH requests or refreshes that user's share statistics.
3. The user is accepted if they meet the configured minimum number of shared files **and** shared folders.
4. If the user does not meet the threshold, DELEECH marks them as a leecher candidate.
5. When an upload starts, the plugin can:
   - send a warning message,
   - increment a strike counter,
   - repeat warnings after a configurable number of uploads,
   - ban the user after enough warnings,
   - or ban immediately when the leecher upload quota is exceeded.
6. Ban history and strike state are persisted in a local SQLite database.

The plugin also attempts to verify suspicious share counts by requesting the user's actual shares from the peer before taking final action.

---

## Core behavior

### Minimum share requirements

A user is considered acceptable when all configured conditions are true:

- `num_files >= configured minimum` (default: 60)
- `num_folders >= configured minimum` (default: 1)
- `shared_size_mb >= min_shared_mb` (default: 50 MB)
- `avg_file_size_kb >= min_avg_file_kb` (default: 500 KB)

Default values:

- **60 files**
- **1 public folder**
- **50 MB total shared size**
- **500 KB average file size**

### Suspicious-user heuristics

Even if a user appears to meet the minimum threshold according to Soulseek server stats, the plugin treats certain patterns as suspicious and triggers a deep peer share verification (`core.userbrowse.request_user_shares`).

Matching a suspicious pattern on server stats is **only a suspicion trigger**: it forces direct inspection of the peer's actual shares and does **not** convict or ban the user. If the peer's actual shares meet the file, folder, and size requirements, they are cleared.

The plugin checks against curated known scraper/bot fake share profiles:

- `(1000, 50)` — Classic 20:1 Soulseek bot/scraper hardcoded profile
- `(2000, 100)` — 20:1 scaled bot profile
- `(1500, 75)` — 20:1 scaled bot profile
- `(500, 25)` — 20:1 minimal scraper profile
- `(3000, 150)` — 20:1 extended scraper profile
- `(100, 50)` — Community-reported 2:1 throwaway Spotify bot pattern
- `(500, 50)` — 10:1 round profile
- `(250, 25)` — 10:1 round profile
- `(100, 10)` — 10:1 minimal fake share profile
- `(50, 10)` — Bots with random names of 12 capitals and digits
- More folders than files when `num_folders > 5` (empty folder dummy generation)
- More than `2000 files per folder` (unusually flat single-folder dump)

#### Users who don't send their share list

There are innocent reasons for a missing answer, so silence alone doesn't count against anyone:

| Situation | Reaction |
|---|---|
| Connection failed or broke off, or one of you went offline | none, the check is repeated the next time they queue a file |
| List is still arriving after 5 minutes | keep waiting |
| No answer within 5 minutes, and the server reports too few files or one of the number combinations above | treated as a leecher, with the normal warnings |
| No answer within 5 minutes, and the server only reports an unusual ratio of files to folders | accepted, and checked again after `verified_cache_days` |

If a user sends their list later and shares enough, they are cleared again.

### Warnings and repeat cycle

When a user is identified as a leecher, DELEECH can send a private message. That message supports placeholders such as:

- `%files%`
- `%folders%`
- `%leecher%`

Warnings are sent when an upload starts. The warning frequency is controlled by the `msg_repeat_after` parameter. The plugin uses an internal state machine such as `pending_leecher`, `processed_leecher<nn>`, `pending_ban`, and `check_before_ban` to control when the message is repeated.

### Automatic bans

If automatic banning is enabled, the plugin increments strikes and bans users once they have received the configured number of warnings.

Default values:

- `auto_ban_leechers = True`
- `auto_ban_after = 3`

The current implementation bans when:

- the strike count reaches `auto_ban_after`, or
- the user's downloaded volume exceeds `leecher_quota_mb`. This is used to handle high volume leechers. 

Before the final ban in the normal warning path, DELEECH performs one more share verification request, sent together with the last warning:

- If the user now shares enough, their strikes are cleared and they are not banned.
- If the shares are still insufficient, the ban takes effect when their next upload starts.
- If the user doesn't answer the request within 5 minutes, they are banned as well when their next upload starts. If a late answer shows sufficient shares, the ban is lifted again.
- If the request couldn't be delivered or the answer broke off, or Nicotine+ was restarted in the meantime, the request is repeated when their next upload starts. Their downloads still count towards `leecher_quota_mb`.

If `auto_ban_after` is raised while a user is waiting to be banned, they go back to receiving warnings until the new limit is reached.

### Ban duration growth (Fibonacci & Exponential)

Ban length escalates with recidivism (`unban_count`). By default, DELEECH uses a **Fibonacci progression**:

| Offense | Ban Duration (Fibonacci) |
|---|---|
| 1st Ban | **1 day** |
| 2nd Ban | **2 days** |
| 3rd Ban | **3 days** |
| 4th Ban | **5 days** |
| 5th Ban | **8 days** |
| 6th Ban | **13 days** |
| 7th Ban | **21 days** |
| 8th Ban | **34 days** |
| 9th Ban | **55 days** |
| 10th Ban | **89 days** |

The progression mode is configurable via `ban_progression` (`fibonacci` or `exponential`). In exponential mode:

```text
ban_days = int(10 ** (unban_count / 5))
```

### Username patterns

Bots often have generated names, take a single file and never come back, so warnings don't help against them. Users whose name matches one of the `banned_name_patterns` are banned as soon as they queue a file.

The plugin also looks for new patterns, at startup and once a day. It compares the names of all leechers found so far with those of users who share enough, and looks for three types of names:

- random characters of a fixed length, such as `K7QX2M9VB4TZ`
- a fixed word followed by random characters or a number, such as `example_0a1b2c3d4e5f6a7b`
- words combined with a number of fixed length, such as `paperPigeon1234`

A pattern is suggested if at least 5 leechers match, at most 2% of all matching users share enough, and this is unlikely to be a coincidence. Each suggestion is logged once, with the number of matching users and some examples. Enter `/namepatterns` in any chat to see all current suggestions; only you can see the result.

Patterns are never added automatically. Check the examples, then copy the pattern to the plugin settings if you agree.

### Automatic unban

When a banned user appears again, the plugin checks the stored `ban_end_date`. If the ban has expired, it automatically unbans the user and clears the active strike state, including the uploaded volume counted towards the quota. The user's shares are checked again the next time they queue an upload.

Manual bans and username pattern bans have no end date and are never lifted automatically, even if the user later shares enough. Use **Unban Selected** or Nicotine+'s own menu to lift them.

### Upload quota

The plugin tracks how many megabytes a leecher has downloaded in total and can ban once the configured quota is exceeded.

Default value:

- `leecher_quota_mb = 200`

### Rud-o-meter (AI rating of rude replies)

Some users answer a warning with insults. The rud-o-meter lets a web AI service rate these replies from 0 (friendly) to 10 (threats or hate), and reacts to the score. It is **off by default**, and starts in **trial mode**, which only shows what would have happened.

| Score | Meaning | Example | Default reaction |
|---|---|---|---|
| 0-1 | friendly or neutral | "am I not sharing?" | none |
| 2-3 | annoyed or curt, but not disrespectful | "please do not spam me" | none |
| 4-5 | rude: dismissive or mocking, or swearing that isn't aimed at you | "blah blah blah" | extra strike |
| 6 | hostile: open contempt, but no clear insult | "You really think you matter with your little file collection? How sad." | temporary ban, unless already banned |
| 7 | insulting: personal insults, or swearing aimed at you | "fuck off" | permanent ban |
| 8 | especially degrading or piled-up insults | "fuck off you worthless piece of shit, you fat ugly idiot" | permanent ban |
| 9-10 | severe abuse: hate, threats, or wishing harm | "I hope you get cancer and die" | permanent ban |

The scale is also explained in the plugin settings. Scores for the same text can differ slightly between AI models.

Replies with a score of 4 or more are also shown in the monitor tab. Each limit can be changed; if a score reaches several limits, only the most severe reaction applies. A temporary ban lasts as long as the next ban for leeching would, and turns into a permanent one if the user gets a score of 7 or more. Extra strikes count like the strikes for warnings, so they can trigger the final share check and a ban. They are not added if automatic banning is disabled, or if the user shares enough by now or is already banned. Permanent bans can be lifted with **Unban Selected**.

**Choosing a service** (`rude_provider`):

- **Claude (API key)**: billed per use. Claude subscriptions can't be used, since Anthropic does not allow that for third-party apps.
- **ChatGPT (subscription)**: uses the allowance included in your ChatGPT plan. This needs a paid plan (Go, Plus, Pro or Business), free accounts don't work. Select **Continue with ChatGPT** at the end of the plugin settings to sign in.
- **OpenRouter (sign in)**: one account for many AI models, including Claude. Select **Continue with OpenRouter** at the end of the plugin settings; there is no API key to enter. Most models need prepaid credit. Some are free, but their providers may store the messages or use them for training.
- **Other web service (API key)**: any service with an OpenAI compatible chat completions API. Set its address, API key and model.

Enter `/rudometer <text>` in any chat to test the setup. The result appears in the log, and the text is not sent to anyone but the AI service.

**Privacy and cost:**

- Only private messages from users who were warned in the last 14 days are rated, never those of buddies.
- The text of these messages and your warning message are sent to the selected service. Both usernames are replaced with `[name]`.
- Only score, reason and reaction are stored, not the message itself. They are deleted after 90 days.
- Lines sent within 10 seconds are rated together, with at most 10 ratings per user and 100 in total per day.
- API keys are stored unencrypted in the Nicotine+ configuration file, and sign-ins in `deleech_chatgpt.json` and `deleech_openrouter.json` in the Nicotine+ data folder. Don't share these files.

If a rating fails, nothing happens to the user. After an error, ratings pause for a while and the reason is logged.

---

## Configuration

The plugin defines the following user-facing settings:

| Setting | Default | Purpose |
|---|---:|---|
| `message` | warning text | Private message sent to leechers |
| `ban_message` | short ban notice | Message sent after ban |
| `open_private_chat` | `True` | Opens a chat tab when messaging |
| `msg_repeat_after` | `5` | Number of uploads before warning is repeated |
| `auto_ban_leechers` | `True` | Enables automatic banning |
| `auto_ban_after` | `3` | Number of warnings before ban |
| `auto_unban_leechers` | `True` | Exposed in settings metadata |
| `leecher_quota_mb` | `200` | Allowed downloaded volume before forced ban |
| `num_files` | `60` | Minimum required shared files |
| `num_folders` | `1` | Minimum required shared public folders |
| `min_shared_mb` | `50` | Minimum total shared data in MB (0 to disable) |
| `min_avg_file_kb` | `500` | Minimum average file size in KB to catch dummy files |
| `ban_progression` | `fibonacci` | Ban escalation formula (`fibonacci` or `exponential`) |
| `verified_cache_days` | `14` | Days to cache verified peers who meet share thresholds (0 to disable) |
| `show_ui_tab` | `True` | Displays dedicated DELEECH Monitor tab in main window |
| `debug_log` | `False` | Enables debug logging. Messages about a user start with the user name, a colon and a tab |
| `banned_name_patterns` | `^LeecherNameHere` | Regular expressions, one per line. Users with a matching name are banned permanently as soon as they queue a file, without warning. Upper and lower case matter, start a pattern with `(?i)` to ignore them |
| `rude_provider` | `Off` | AI service for the rud-o-meter |
| `rude_trial_mode` | `True` | Only shows what the rud-o-meter would do |
| `rude_show_from` | `4` | Score from which replies are shown in the monitor tab |
| `rude_strike_from` | `4` | Score from which an extra strike is added (11 = never) |
| `rude_temp_ban_from` | `6` | Score from which users are banned temporarily, unless already banned (11 = never) |
| `rude_ban_from` | `7` | Score from which users are banned permanently (11 = never) |
| `rude_claude_api_key` | empty | Claude API key; if empty, `ANTHROPIC_API_KEY` is used |
| `rude_claude_model` | `claude-opus-5-5` | Claude model (Haiku 5.5, Sonnet 5.5, Opus 5.5 or Fable 5.2) |
| `rude_chatgpt_model` | empty | ChatGPT model; if empty, the first one available for your plan |
| `rude_openrouter_model` | `anthropic/claude-haiku-5.5` | OpenRouter model |
| `rude_other_url` | empty | Address of another web service |
| `rude_other_api_key` | empty | API key of that service |
| `rude_other_model` | empty | Model of that service |

---

## DELEECH Monitor Tab (UI Transparency)

When `show_ui_tab` is enabled, DELEECH embeds a dedicated tab directly into the Nicotine+ main window.

### Features
- **User List**: Leechers, users being checked and banned users, with status, reason, strikes, downloaded data vs. quota, unbans (a high number indicates a notorious leecher), and last activity. More columns (total strikes, rud-o-meter) can be shown by right-clicking a column header.
- **Banned Users**: Includes users banned by name pattern. Bans you set by hand are only shown if the user has a DELEECH record.
- **Reason**: Why someone is a leecher (`No files shared`, `Shares too little`, `No share list sent`) or banned (such as `3 warnings`, `Quota exceeded`, `Name pattern`, `Rudeness`, `By hand`). For users recorded by older versions, the reason is derived from the available data.
- **Views & Filter**: Filter by user name, status or reason, and choose which users to show:
  - **All**: Everyone DELEECH knows, including users without strikes or with expired strikes.
  - **Active**: Leechers and users being checked who are downloading or waiting in the queue right now.
  - **Warned**: Users with strikes who aren't downloading at the moment, with their last known status.
  - **Banned**: Banned users.

  The filter text is kept across restarts, the view always starts with *All*.
- **Counters**: Active, warned and banned users in the title bar. Click on a number to show these users.
- **Buttons** (also in the right-click menu, along with Nicotine+'s *User Actions*):
  - **Browse Shares**: Opens Nicotine+'s share browser for the selected user.
  - **Unban Selected**: Lifts the ban of the selected users, including bans set by hand. Only available if a banned user is selected, other selected users are left alone. Users whose name matches a banned pattern are banned again when they queue a file.
  - **Reset Strikes**: Clears the strikes of the selected users. Rud-o-meter results are removed as well.
  - Both ask for confirmation if they apply to more than one user.
  - **Tools**: *Refresh*, *Suggest Name Patterns* and *Restore Latest Backup* (asks for confirmation).
  - **Configure DELEECH**: Opens the plugin preferences.
- **Headless & Cross-GTK Resilience**: Dispatches UI updates via `GLib.idle_add` for thread safety, safely degrades when running in CLI/headless mode, and adapts to both GTK 3 and GTK 4 container models.

---

## State Persistence & SQLite Architecture

DELEECH stores its state in a local SQLite database named:

```text
deleech.db
```

The file is created in the Nicotine+ data folder returned by `config.get_user_folders()`.

### Database Engine Hardening
- **WAL Mode (`PRAGMA journal_mode = WAL`)**: Enables non-blocking, concurrent database operations, preventing UI pauses during active file transfers.
- **Native Schema Versioning (`PRAGMA user_version = 5`)**: Embeds the migration version directly in the database header, making database upgrades independent of config file states.

### Table: `strikes`

Tracks leecher history, warnings, and ban cycles:

- `leecher` — username, unique
- `strikes` — current active strike count
- `strikedate` — current strike timestamp
- `is_banned` — whether the user is currently considered banned
- `strikes_total` — lifetime strike count
- `laststrikedate` — latest strike timestamp
- `unban_count` — number of unbans performed
- `unban_date` — latest unban timestamp
- `ban_end_date` — calculated ban expiry
- `mb_uploaded` — total MB uploaded to this user during leecher tracking
- `last_state` — last internal workflow state (e.g. `processed_leecher02`, `pending_ban`)

The plugin resets stale strikes if the last strike is older than **90 days**.

### Table: `verified_peers`

Caches peers whose shared files and folders satisfy all requirements:

- `user` — username, unique
- `num_files` — verified file count
- `num_folders` — verified public folder count
- `shared_size_mb` — verified shared volume in MB
- `verified_at` — timestamp of verification

When a verified peer queues an upload, DELEECH recognizes them immediately within the `verified_cache_days` window (default: 14 days), bypassing redundant Soulseek server queries. If a user receives a strike or ban in the future, their entry is immediately evicted from the cache.

### Table: `rudeness`

Stores rud-o-meter results for 90 days:

- `user` — username
- `rated_at` — timestamp of the rating
- `score` — 0 to 10
- `reason` — short explanation by the AI
- `reaction` — `shown`, `extra strike`, `banned for <n> days` or `banned`; in trial mode `would strike`, `would ban for <n> days` or `would ban`

### State Machine Rehydration

On plugin initialization, DELEECH inspects `deleech.db` and rehydrates non-expired enforcement states into `self.probed_users`. When Nicotine+ restarts, users who were mid-warning or pending ban do not have their progression reset to zero, ensuring uninterrupted anti-leeching surveillance across client sessions.

### Database Storage & Automatic Migration

DELEECH stores its SQLite database (`deleech.db`) directly in the plugin directory (`plugins/DELEECH/`) and safety backups in the `backups/` subdirectory.

- **Automatic Legacy Migration**: On startup, DELEECH checks if an older database file exists in the legacy Nicotine+ data directory (`<nicotine_data>/deleech.db`). If present, it automatically moves the database and any associated SQLite WAL (`-wal`) and SHM (`-shm`) files to `plugins/DELEECH/deleech.db`. Any historical backups in `<nicotine_data>/deleech_backups/` are also moved into `plugins/DELEECH/backups/`.

### Database Backups & Revert System

DELEECH manages safety backups in the `backups/` subfolder of the plugin folder:

1. **Startup Backups**:
   - Every time Nicotine+ starts with DELEECH enabled, an atomic snapshot is taken: `deleech_backup_YYYY-MM-DD_HH-MM-SS.db` in `plugins/DELEECH/backups/`.
   - DELEECH automatically prunes older startup backups, keeping at most **10** backups.
2. **Reverting to Latest Backup**:
   - **In Configuration**: Navigate to **Preferences → Plugins → DELEECH → Settings**. A dedicated **Database Backups** section at the end of the settings shows the latest backup and provides a **Restore…** button.
   - **In Monitor Tab**: Choose **Tools → Restore Latest Backup**.
   - Both ask for confirmation. If another program is writing to the database, restoring fails after a few seconds and the database stays as it is.
3. **Replaced Database Archival**:
   - When a revert is initiated, the currently active database is archived before being overwritten: `deleech_replaced_YYYY-MM-DD_HH-MM-SS.db`.
   - DELEECH automatically prunes older replacement archives, keeping at most **10** replaced database files.

---

## Monitor Window & GUI Integration

DELEECH includes an integrated GTK4 / Adwaita monitor tab docked directly into the main Nicotine+ window notebook.

### Features
- **Live Surveillance**: Shows real-time leecher states (such as `Leecher, warned`, `Ban at next upload`, `Checking share list`, `Banned permanently` or `Quota exceeded`).
- **Counters**: Active, warned and banned users.
- **Auto-Refreshing UI**: The tracking list and metrics automatically refresh at configurable intervals (default: 30 seconds) via a background GLib timer, ensuring you always see up-to-date ban timers and status without manual interaction.
- **Accurate Numeric Sorting**: Backed by typed GObject columns (`UINT`, `UINT64`) so strikes, upload sizes, and unban counts sort accurately instead of alphabetically.
- **Persistent Preferences**: Column layouts, widths, and sort order are saved across restarts.
- **Interactive Controls**:
  - Views (all, active, warned, banned) and a live filter by user name, status or reason.
  - Multi-select manual unban (`Unban Selected`).
  - Multi-select strike forgiveness (`Reset Strikes`).
  - Direct share browser access (`Browse Shares` or double-clicking any row).
  - Right-click context menu with Nicotine+'s *User Actions* submenu.

For complete technical documentation, widget hierarchy, sequence diagrams, and lifecycle specifications, see [MONITOR.md](MONITOR.md).

---

## Installation

### Option 1: manual install

1. Download or clone this repository.
2. Copy the `DELEECH` directory into your Nicotine+ plugins directory.
3. Restart Nicotine+ or reload plugins.
4. Enable **DELEECH** in the Nicotine+ plugin manager.
5. Review the default thresholds before using it on a live account.

### Expected plugin layout

```text
DELEECH/
├── README.md
└── DELEECH/
    ├── __init__.py
    ├── deleech_patterns.py
    ├── deleech_rudometer.py
    └── PLUGININFO
```

---

## Runtime integration points

The plugin is built around Nicotine+ plugin callbacks and APIs such as:

- `loaded_notification()`
- `upload_queued_notification()`
- `upload_started_notification()`
- `user_stats_notification()`
- `user_status_notification()`
- `incoming_private_chat_notification()`
- `core.users.request_user_stats()`
- `core.userbrowse.request_user_shares()`
- `core.network_filter.ban_user()`
- `core.network_filter.unban_user()`

So this is not a standalone Python utility; it is a Nicotine+ plugin that depends on the Nicotine+ plugin/runtime environment.

---

## Known limitations

1. **Buddies are exempted** from enforcement even if they do not meet the configured share thresholds.
2. **Interception occurs at transfer start.** Warnings, strikes, and bans take effect when an upload starts (`upload_started_notification`), stopping repeat offenders before they download files.
3. **Suspicious-user heuristics are opinionated.** Some legitimate users with round-number statistics may be forced into additional verification.
4. **The plugin depends on filesystem access to the transferred file path** in order to calculate the completed upload size.
5. **AI ratings can be wrong**, especially for irony and slang. Check the results in trial mode before letting the rud-o-meter ban anyone.

---

## Metadata

From `PLUGININFO`:

- **Name:** `DELEECH`
- **Description:** `Leech detector SQLite version`
- **Version:** `2026-12-20r00`
- **Author:** `Paradigm_city`

---

## License

The source files declare:

- `SPDX-License-Identifier: GPL-3.0-or-later`
