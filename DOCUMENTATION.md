# TeleFlow — Technical & User Documentation

Welcome to the official documentation for **TeleFlow**, a modular, high-performance Telegram Channel Automation Platform. TeleFlow is designed to bridge channels and groups together, providing real-time forwarding, live content synchronization (Edits, Deletes, Reactions), advanced text replacements, regular expression rules, and precise media-type filtering.

---

## 📖 Table of Contents
1. [Platform Architecture & Workflows](#1-platform-architecture--workflows)
2. [Folder & File Directory Map](#2-folder--file-directory-map)
3. [Setup & Installation](#3-setup--installation)
4. [UserBot Commands Reference](#4-userbot-commands-reference)
5. [Interactive Assistant Bot UI Guide](#5-interactive-assistant-bot-ui-guide)
6. [Advanced Feature Deep Dives](#6-advanced-feature-deep-dives)
0. [X10 Enhancements](#0-x10-enhancements-this-release)
7. [Database Schema Definition](#7-database-schema-definition)


---

## 0. X10 Enhancements (this release)

This release integrates the useful capabilities of the *forward-main* reference
project into TeleFlow's own architecture (Telethon UserBot + Assistant Bot,
SQLite/MongoDB). Nothing from the reference project's account-pool, Aiogram or
subscription infrastructure was brought over. The full audit, file list,
migration notes, measurements and test results are in **[INTEGRATION_REPORT.md](INTEGRATION_REPORT.md)**.

### 0.1 Where things live

| Capability | Module |
|---|---|
| Route configuration cache (one load per route instead of ~7 queries per target per message) | `modules/route_config.py` |
| Keyword / sender / presence filters | `modules/filters.py` |
| Precise media kinds | `modules/media_types.py` |
| Entity-aware text pipeline: link ops, bold, small caps, fonts, `[label](url)` | `modules/textproc.py` |
| Regex guard (validation + hard timeout) | `core/safe_regex.py` |
| Delayed per-route queues, FloodWait re-queue | `modules/scheduler.py` |
| Loop prevention with origin chains (chain routing works, cycles are cut) | `modules/loop_guard.py` |
| Media replacement via Saved Messages | `modules/media_replace.py` |
| History cloning (resumable jobs) | `modules/history_clone.py` |
| Statistics (buffered, flushed to `route_stats`) | `modules/stats.py` |
| New tables / settings storage (SQLite + MongoDB) | `database/extensions.py` |
| Dashboard sections + wizards | `assistant/x10_dashboard.py`, `assistant/x10_conversation.py` |
| Command-line equivalents | `commands/routes.py` |

### 0.2 Dashboard map

`/start` opens the Control Dashboard (six buttons in three rows; every bot text is rendered in bold small caps with plain Unicode symbols instead of emoji):

```
◆ Manage Routes   │ ◉ Statistics       ⊕ Join Chat   │ ⊙ System Status       ♛ Super Users │ ▣ DB Dashboard
```

**◆ Manage Routes** → tap a route. The hub message has four sections separated by a light dashed rule — route and status (`☰ Source`, `◎ Target`, active/paused · mode · delay), what is forwarded (filters, text/replacements/regex, header/footer, links, style), how it is delivered (source buttons, custom buttons, media replacement, sync) and the statistics — one short line per setting and no blank lines.

Keyboard — 13 buttons: six rows of two, then one full-width row:

```
 ▮▮ Pause / ▸ Resume  │ ◉ Statistics
 ⇄ Forwarding         │ ◈ Filters
 ✎ Text & Style       │ ▭ Buttons           links · style · replacements · regex · header/footer
 ⇌ Sync               │ ❏ Media Replace     per kind: set file / preview / remove
 ⇊ History Cloning    │ ⊘ Delete Route      cloning: start (count) · progress · stop · resume
 ❐ Duplicate          │ ↺ Reset Settings
 ◄ Routes (full width)
```

**◉ Statistics** — totals, success rate and per-route figures for 7 / 30 / 365 days.

### 0.3 Route settings (defaults = the original behaviour)

```json
{
  "mode": "copy", "delay": 0, "src_buttons": "keep_links",
  "keywords": {"need": [], "block": [], "need_mode": "any", "case_sensitive": false, "exact": false},
  "senders": {"allow": [], "block": []},
  "conditions": {"urls": "any", "tg_links": "any", "buttons": "any", "caption": "any"},
  "links": {"at": "off", "at_to": "", "web": "off", "web_to": "", "tg": "off", "tg_to": ""},
  "style": {"nolinks": false, "notext": false, "bold": false, "caps": false, "fonts": true},
  "sync": {"edit": true, "delete": true, "reply": true, "pin": true, "reaction": true}
}
```

* **Synchronization is on by default** for edits, deletions, replies, pins and reactions; each can be turned off per route (🔁 Synchronization). Deletions need delete rights and pins need pin rights for the UserBot in the target; missing rights are logged once per hour per target.
* **Deleted source messages are never reposted**: if a source message is deleted while its copy is still waiting in a delay / FloodWait queue or being sent, the copy is dropped, and a deletion that arrives before the mapping is written is retried briefly.
* **Link operations are independent**: Telegram links (`t.me/…`, `telegram.me/…`, `telegram.dog/…`, `tg://…`, with or without `https://`) are only ever touched by the *Telegram links* setting, never by the *Web links* setting — even though Telegram itself tags `https://t.me/…` as a plain URL.

* `src_buttons`: `keep` (URL buttons stay buttons) · `links` (become text links) · `keep_links` (both, original behaviour) · `remove`. The legacy **Inline Buttons** media filter OFF strips source buttons; custom buttons remain (they are a feature of their own).
* Callback buttons from other bots can never work in a copied message and are dropped.
* `mode: forward` keeps Telegram's "Forwarded from" header; text changes, buttons and media replacement are not applied in that mode (the engine falls back to copy when a route has any).
* History cloning and `.clone` need the UserBot to be a member of the source chat.

### 0.4 New environment variables

None are required. Optional tuning constants live in code (`modules/scheduler.py: ROUTE_QUEUE_SIZE`,
`database/extensions.py: MAX_DELAY / MAX_CLONE / MAX_BUTTONS`, `core/safe_regex.py: REGEX_TIMEOUT`).

### 0.5 New database objects (additive only)

| Table / collection | Purpose | Key |
|---|---|---|
| `route_settings` | one JSON document per route (section 0.3) | (`source_id`, `target_id`) |
| `custom_buttons` | destination inline URL buttons | `id`; indexed by route + position |
| `media_replacements` | replacement file per route and media kind (Saved-Messages message id) | (`source_id`, `target_id`, `media_kind`) |
| `history_jobs` | history-copy jobs with the pending-id checkpoint | `id` |
| `route_stats` | sent / failed / skipped per route per day | (`source_id`, `target_id`, `day`) |
| `schema_migrations` | SQLite migration version | `version` |
| `media_filters` columns | `document`, `voice`, `video_note`, `poll`, `contact`, `location` (default 1 = allowed) | — |
| `message_map` index | reverse lookup by (`target_id`, `target_msg_id`) | — |

On MongoDB the same names are collections; integer ids come from a `counters` collection. The migration runs automatically at startup, is idempotent, and never drops or rewrites existing rows (verified against the database shipped with the original archive).

---

## 1. Platform Architecture & Workflows

TeleFlow operates using a **Dual-Engine Architecture** running asynchronously:
*   **UserBot Engine (Telethon Client)**: Logs in as a standard Telegram user account. It monitors source chats for incoming messages, applies transformation filters/replacements, forwards messages to target chats in Copy Mode (without the "Forwarded from" tag), and maintains real-time synchronization for edits, deletes, and reactions.
*   **Assistant Bot Engine (Telethon Bot Client)**: Runs concurrently using a Telegram Bot Token. It acts as an interactive control panel dashboard for the owner/super-users, offering inline menus to modify configurations dynamically.

### Message Flow Workflow

```mermaid
graph TD
    A[New Message in Source Chat] --> B{Is UserBot command? . or /}
    B -- Yes --> C[Ignore message]
    B -- No --> D{Are targets configured for chat?}
    D -- No --> E[Ignore message]
    D -- Yes --> F[Loop through targets]
    F --> G[Resolve Reply Mapping if applicable]
    G --> H[Apply Per-Target Replacements]
    H --> I[Apply Regex Rules if enabled]
    I --> J{Detect Media Type}
    J --> K[sticker/photo/audio/video/gif/text]
    K --> L{Fetch Media Filters for target}
    L --> M{Filter Evaluation}
    M -- Both Media & Text OFF --> N[Skip Target]
    M -- Media OFF / Text ON --> O[Format caption/text, drop file]
    M -- Media ON / Text OFF --> P[Format file, drop caption]
    M -- Both ON --> Q[Prepare file & text]
    Q & O & P --> R{Is Keyboard markup present?}
    R -- Yes & Inline Filter ON --> S[Convert inline buttons to text links]
    R -- Yes & Inline Filter OFF --> T[Strip inline buttons]
    R -- No --> U[Proceed]
    S & T & U --> V[Apply Header & Footer]
    V --> W[Send Copy of Message to Target Chat]
    W --> X[Map Source Msg ID to Target Msg ID in SQLite]
```

---

## 2. Folder & File Directory Map

The following map defines the structural responsibility of each file inside the `TeleFlow` workspace:

```text
TeleFlow/
│
├── bot.py                      # Main entrypoint; boots UserBot + Assistant Bot concurrently.
├── login.py                    # Authorization script to generate Telethon StringSession.
├── loader.py                   # Dynamic handler module registry and runtime controller.
├── config.py                   # System-wide configuration parsing (.env loader).
├── requirements.txt            # Python dependencies (Telethon, SQLite, python-dotenv).
│
├── core/                       # Core system logic
│   ├── client.py               # Singleton clients initializer for UserBot and Bot.
│   ├── logger.py               # Central log decorator and stdout configurations.
│   ├── permissions.py          # Authorization filters (is_bot_owner, authorized_only).
│   └── utils.py                # Command and callback responder helpers.
│
├── database/                   # SQLite persistence layer
│   └── database.py             # Table schema initializations and CRUD operations.
│
├── commands/                   # UserBot command modules
│   ├── channel_manager.py      # Core setup commands (.add, .remove, .list).
│   ├── transform.py            # Transformation management (.replace, .header, /regex_add).
│   ├── super_users.py          # Admin delegation controllers.
│   ├── start.py                # Bot assistant /start redirection.
│   └── ping.py                 # Core latency testing.
│
├── modules/                    # UserBot event listeners
│   ├── forwarder.py            # Primary message forwarding, filtering & text manipulation engine.
│   └── sync.py                 # Core engine syncing message edits, deletes, and reactions.
│
└── assistant/                  # Bot assistant interface
    ├── menu.py                 # Main control dashboard button layout.
    ├── callbacks.py            # Dynamic target link menu, per-target replacements routing.
    ├── media_filter_menu.py    # 7-toggle filter toggles handler (ON/OFF buttons).
    └── regex_conversation.py   # State wizards/dialogs for adding rules interactively.
```

---

## 3. Setup & Installation

### 3.1 Prerequisites
- Python 3.10+ Installed.
- A Telegram Application API Credentials (`API_ID` & `API_HASH`) from [my.telegram.org](https://my.telegram.org).
- A Telegram Bot token created via [@BotFather](https://t.me/BotFather).

### 3.2 Environment Setup
Create a `.env` file in the project root:
```env
API_ID=1234567                     # Your API ID
API_HASH=your_api_hash_here         # Your API Hash
BOT_TOKEN=123456:ABC-DEF1234ghI    # Assistant Bot Token
OWNER_ID=1217850333                # Primary owner Telegram ID (integer)
USERBOT_SESSION=                   # Generated automatically or left blank for manual generation
```

### 3.3 Authorization Login
Run the login script in your terminal to authenticate your UserBot:
```bash
python login.py
```
This generates a Telethon `StringSession` and saves it to your `.env` file automatically.

### 3.4 Starting the Application
Start both engines with the following command:
```bash
python bot.py
```

---

## 4. UserBot Commands Reference

UserBot commands are prefixed with `.` or `/` and can be executed by the authorized account directly in any Telegram chat.

### 4.1 Forward Rules Commands
-   **`.add <source> <target>`**:
    -   *Action*: Establishes a real-time copying stream from a source chat to a target chat.
    -   *Parameters*: User IDs, Channel usernames (e.g. `@my_channel`), or private channel hashes.
    -   *Example*: `.add @source_channel -1004321870647`
-   **`.remove <source> <target>`**:
    -   *Action*: Deletes the copying stream mapping.
    -   *Example*: `.remove @source_channel -1004321870647`
-   **`.list`**:
    -   *Action*: Lists all active forwarding link rules.
-   **`.status`**:
    -   *Action*: Shows engine uptime and rule counts.

### 4.2 Text Transformation Commands
-   **`.replace <source> "<find>" "<replace>"`**:
    -   *Action*: Creates a global source replacement mapping for plain strings.
    -   *Example*: `.replace @source_channel "PromoCode" "MyCode"`
-   **`.replace_del <source> "<find>"`**:
    -   *Action*: Deletes a global text replacement.
-   **`.replace_list <source>`**:
    -   *Action*: Lists all plain string replacements for a source chat.
-   **`.header <source> <target> <text>`**:
    -   *Action*: Prepends a formatted header text to forwarded messages.
    -   *Example*: `.header @source_channel -10012345 `**Breaking News:**``
-   **`.footer <source> <target> <text>`**:
    -   *Action*: Appends a footer text to forwarded messages.
-   **`.clearheader / .clearfooter <source> <target>`**:
    -   *Action*: Removes headers or footers.

### 4.3 Regex Transformation Commands
-   **`/regex_add <source> <rule_name> <pattern> -> <replacement>`**:
    -   *Action*: Adds a regular expression string modification rule.
    -   *Example*: `/regex_add @source_channel hide_links (www|https?)\S+ -> [Link Hidden]`
-   **`/regex_del <source> <rule_name>`**:
    -   *Action*: Removes a regex rule.
-   **`/regex_list <source>`**:
    -   *Action*: Lists regex rules and shows if regex processing is enabled.
-   **`/regex_on <source>` / `/regex_off <source>`**:
    -   *Action*: Globally toggles regex execution for messages arriving in the source chat.

---

## 5. Interactive Assistant Bot UI Guide

The Assistant Bot provides a touch-friendly interface via inline keyboards. Send `/start` to the Bot to access the control panel.

### 5.1 Main Control Dashboard
`/start` replies with the dashboard only. Six buttons in three rows:
*   **Manage Routes**: The X10 route hub (routes list, filters, formatting, buttons, sync, media replacement, cloning, statistics).
*   **Statistics**: Totals and per-route figures for 7 / 30 / 365 days.
*   **Join Chat**: Command the UserBot to join a new channel/group via invite link or username.
*   **System Status**: View live stats, uptime, rule states, and userbot health.
*   **Super Users**: Add/remove authorized users who can control the Bot.
*   **DB Dashboard**: Collection counts, record viewers and backup to Saved Messages.

The former **Manage Chats** entry (chat picker → chat detail page) is no longer on the dashboard. Its screens are kept and still open from a route: **✎ Text & Style → ¶ Header / Footer** shows the same Forwarding Link Details page (header/footer, per-target replacements, regex rules, media filters).

### 5.2 Target Link Detail Page
Clicking a source chat and selecting a configured target opens the **Forwarding Link Details** menu:
1.  **Header / Footer Management**: Tap to modify the header or footer text using guided prompt chats.
2.  **Per-Target Replacements**: Manage plain-text replacements applying *only* to this target channel.
3.  **Regex Rules**: View regex settings.
4.  **Media Filters**: Open the custom 7-toggle media filter screen.
5.  **Delete Target Link**: Instantly destroy the target link.

### 5.3 Media Filters Menu (13 toggles)
This screen lets you toggle ON (●) or OFF (○) what content gets sent to this specific target:
*   **Text ●/○**: Text-only messages.
*   **Sticker ●/○**: Sticker forwards.
*   **Photo ●/○**: Photo images.
*   **Audio ●/○**: Music/voice files.
*   **Video ●/○**: Standard videos.
*   **GIF ●/○**: Silent looping animated files.
*   **Inline Buttons ●/○**: Converts links/buttons inside incoming messages.

---

## 6. Advanced Feature Deep Dives

### 6.1 Inline Buttons to Markdown Conversion
Because Telegram UserBots represent standard human accounts, they cannot natively attach interactive inline keyboards (`reply_markup`) to outgoing messages (Telegram restricts this privilege to actual bots).

To solve this, when **Inline Buttons** filter is set to **ON** (●):
1.  TeleFlow scans incoming messages for `ReplyInlineMarkup`.
2.  It parses button rows and checks button types.
3.  If a URL button (`KeyboardButtonUrl`) is found, it converts it to: `[Button Label](URL)`.
4.  Other buttons are converted to labeled text: `[Button Label]`.
5.  All labels are joined (separated by ` | ` for the same row) and appended at the bottom of the forwarded text or media caption.

*If set to **OFF** (○), buttons are completely stripped from the forwarded message.*

### 6.2 GIF Detection & Forwarding
GIFs in Telegram are not sent as simple videos; they are technically silent `Document` objects with the `DocumentAttributeAnimated` attribute. TeleFlow accurately checks this attribute:
```python
is_gif = False
if msg.document:
    if any(isinstance(x, DocumentAttributeAnimated) for x in msg.document.attributes):
        is_gif = True
```
This isolates GIFs from standard videos or photos, allowing the **GIF Filter** to operate correctly without throwing AttributeErrors.

### 6.3 Content Filtering Logic Matrix
The forwarder uses the following matrix to decide what goes through to a target chat:

| Media Allowed | Text Allowed | Incoming Message Type | Final Forward Outcome |
| :--- | :--- | :--- | :--- |
| **ON** (1) | **ON** (1) | Media + Caption | Media file sent with the full caption. |
| **ON** (1) | **OFF** (0) | Media + Caption | Media file sent without a caption. |
| **OFF** (0) | **ON** (1) | Media + Caption | Only the caption is sent as a plain text message. |
| **OFF** (0) | **OFF** (0) | Media + Caption | Message is skipped entirely. |
| — | **ON** (1) | Text Only | Text message sent. |
| — | **OFF** (0) | Text Only | Message is skipped entirely. |

### 6.4 Edit, Delete & Reaction Synchronization
-   **Edit Sync**: Whenever a message in a source chat is modified, `MessageEdited` triggers. TeleFlow queries the database mapping (`message_map`), applies replacements, runs regex, appends headers/footers/inline-text, and edits the target message.
-   **Delete Sync**: When a message is deleted, the `MessageDeleted` event triggers. TeleFlow deletes the corresponding target messages and cleans up the SQLite mapping records.
-   **Reaction Sync**: Tracks raw `UpdateMessageReactions` events, extracts the emoji characters, and applies matching reactions to the target message.

---

## 7. Database Schema Definition

TeleFlow uses an SQLite database located at `data/userbot.db` with the following tables:

### 7.1 `forwards` Table
Tracks active forwarding configurations:
```sql
CREATE TABLE forwards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    is_active INTEGER DEFAULT 1,
    UNIQUE(source_id, target_id)
);
```

### 7.2 `media_filters` Table
Tracks per-link media-type settings (1 = ON, 0 = OFF):
```sql
CREATE TABLE media_filters (
    source_id   INTEGER NOT NULL,
    target_id   INTEGER NOT NULL,
    text        INTEGER DEFAULT 1,
    sticker     INTEGER DEFAULT 1,
    photo       INTEGER DEFAULT 1,
    audio       INTEGER DEFAULT 1,
    video       INTEGER DEFAULT 1,
    gif         INTEGER DEFAULT 1,
    inline_btn  INTEGER DEFAULT 1,
    PRIMARY KEY (source_id, target_id)
);
```

### 7.3 `replacements` Table
Stores replacements (source-wide if `target_id` is `NULL`, or specific to a forwarding link if `target_id` is set):
```sql
CREATE TABLE replacements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    target_id INTEGER,
    find_text TEXT NOT NULL,
    replace_text TEXT NOT NULL,
    UNIQUE(source_id, target_id, find_text)
);
```

### 7.4 `regex_rules` Table
Stores regex patterns per source chat:
```sql
CREATE TABLE regex_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    rule_name TEXT NOT NULL,
    pattern TEXT NOT NULL,
    replacement TEXT NOT NULL,
    created_at INTEGER DEFAULT (CAST(strftime('%s','now') AS INTEGER)),
    UNIQUE(source_id, rule_name)
);
```

### 7.5 `message_map` Table
Maintains IDs mapping for edit/delete synchronization:
```sql
CREATE TABLE message_map (
    source_id INTEGER NOT NULL,
    source_msg_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    target_msg_id INTEGER NOT NULL,
    PRIMARY KEY(source_id, source_msg_id, target_id)
);
```
