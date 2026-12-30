# TELEFLOW — X10 Integration Report

Upgraded project: **TELEFLOW-X10-ENHANCED** (complete, not a patch set)
Reference project: **forward-main** (BASE — reference only; nothing of its Aiogram / account-pool / subscription architecture was transferred)
Scope rule honoured: TeleFlow's identity, Telethon UserBot + Assistant Bot architecture, owner / super-user permission system, session handling, project layout, deployment files and both database backends are preserved.

---

## 1. Audit summary (what the code actually did, not what the README said)

| Area | TELEFLOW before (verified in source) | BASE reference | Notes |
|---|---|---|---|
| Forward modes | Copy only; native forward only as a hidden special case for already-forwarded messages | per-rule `fwd` flag | — |
| Routing | 1→1, 1→many; chain routing (A→B→C) was **blocked** by the loop guard | chain + `makes_loop` cycle check | — |
| Media kinds | 7 toggles; documents classified as "photo"; polls/contacts/locations failed to send | 11 precise kinds | — |
| Buttons | Raw source markup passed through (incl. dead callback buttons); link conversion **crashed** on Telethon ≥ 1.41 (`KeyboardButtonUrl` no longer exists) | URL buttons kept; custom buttons | latent bug |
| Text | Replacements + regex with entity shifting (UTF-16 correct); markdown header/footer ran **into the body** (`"HeadHello"`) | link ops, small caps, fonts | latent bug |
| Filters | media types only | keywords, senders | — |
| Delay / queue | none | 0–60 s sleep inside the handler | — |
| Sync | edit (buttons stripped on edit), delete, reaction | edit, delete, pin | — |
| Media replacement, history copy, stats | none | present | — |
| Hot path | ~19 DB calls per message for 2 targets, synchronous on the event loop; FloodWait on one target blocked all targets | cached rule set | — |
| Dashboard | Chat list, replacements, regex, header/footer, 7 media toggles, super users, DB dashboard | rule hub with sections | — |

## 2. Feature integration report

Status legend — **Integrated**: implemented, wired into the engine and the dashboard, covered by tests. **Partial**: implemented with a stated limitation. **Not integrated**: deliberately excluded (reason given).

### 2.1 Forwarding engine (prompt §3)

| Feature | Previous TELEFLOW | BASE reference | New location | Status | Tests |
|---|---|---|---|---|---|
| Copy / native forward mode per route | copy only | `cfg.fwd` | `modules/forwarder.py` (`can_native_forward`), dashboard 🚦 | Integrated | `test_forwarder.py::test_native_forward_mode_and_fallback_to_copy` |
| 1→1, 1→many, many→1, many→many | yes | yes | unchanged route model | Integrated (existing) | `test_copy_mode_text_with_entities_and_mapping` |
| Chain forwarding with loop prevention | blocked | runtime only | `modules/loop_guard.py` (origin chains) + `database/extensions.py::makes_loop` | Integrated | `test_chain_forwarding_allowed_and_loop_cut`, `test_scheduler_loopguard.py` |
| Duplicate forwarding prevention | none | — | `loop_guard.is_duplicate_event`, history dedup by mapping | Integrated | `test_duplicate_event_is_ignored`, `test_history_job_copies_with_transforms_and_dedup` |
| Pause / resume per route | `is_active` existed, no UI | status | `set_route_active`, hub ⏸️/▶️, `.pause/.resume` | Integrated | `test_toggle_persists_and_rerenders` |
| Media kinds (text, photo, video, GIF, document, audio, voice, round video, sticker, poll, contact, location) | 7, mis-classified | `kind_of` | `modules/media_types.py`, `media_filters` columns | Integrated (polls/contacts/locations sent via native forward fallback — Telegram cannot re-send them from a media object) | `test_media_filters_caption_only_and_skip`, `test_poll_uses_native_forward_fallback` |
| Albums | buffered, photo/text only | buffered | `forwarder._buffer_album_message`, `process_album_target` | Integrated (bounded: 10 items, 1.5 s from first item) | `test_album_grouping_mapping_and_filtering` |
| Reply mapping | yes | yes | `process_route_target` (toggle `sync.reply`) | Integrated | `test_reply_mapping_and_sync_reply_toggle` |

### 2.2 Filters (prompt §3B)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Keyword whitelist / blacklist | none | `need`/`block` | `modules/filters.py`, `keywords` settings | Integrated | `test_filters.py` |
| AND / OR logic, case sensitivity, exact word | none | substring only | `need_mode`, `case_sensitive`, `exact` | Integrated | `test_keywords_any_all_case_exact` |
| Sender allow / block (IDs, @usernames) | none | `block_users` | `senders` settings | Integrated | `test_sender_filters`, `test_sender_filters` (forwarder) |
| URL / Telegram-link / button / caption presence conditions | none | — | `conditions` settings | Integrated | `test_condition_only_messages_with_urls` |
| Per-route independence, legacy media-filter compatibility | yes | — | all settings keyed by (`source_id`, `target_id`) | Integrated | `test_settings_defaults_are_legacy_behaviour` |

### 2.3 Text & formatting (prompt §4)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Plain replacements (per source / per target, entities) | yes | case-insensitive | `modules/textproc.py` (moved, unchanged behaviour) | Integrated | `test_header_footer_replacements_regex_and_links` |
| Link operations per class (@mentions / web / Telegram) keep–remove–replace | none | `apply_linkops` | `apply_link_ops` (entity-aware) | Integrated | `test_link_ops_keep_remove_replace` |
| Remove all links / remove original text | none | `nolinks` / `notext` | `style` settings | Integrated | `test_style_options` |
| Header / footer per target, enable/disable/clear, markdown + premium entities + `[label](url)` | yes (separator bug) | `md_to_a` | `build_outgoing_text` (blocks separated) | Integrated (bug fixed) | `test_block_separator_bug_is_fixed` |
| Regex: multiple, named, add/remove, enable/disable, validation | yes | — | legacy screens + `core/safe_regex.py` validation | Integrated | `test_safe_regex.py` |
| Catastrophic backtracking protection | none | none | `core/safe_regex.py` (heuristic + hard timeout) | Integrated | `test_hard_timeout_stops_catastrophic_pattern` |
| Bold, small caps (`{literal}` protection), inline fonts, formatting preservation | none | `caps`, `apply_fonts` | `apply_bold`, `apply_caps`, `apply_fonts` | Integrated | `test_bold_and_caps`, `test_fonts_and_literals` |
| UTF-16 entity offsets, no markdown when entities exist | yes | HTML pipeline | unchanged strategy, final entity clamp | Integrated | `test_build_outgoing_text_blocks_and_styles` |

### 2.4 Media replacement (prompt §5)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Replace photo/video/document/audio/sticker/… per route | none | Saved-Messages technique | `modules/media_replace.py`, `media_replacements` table, dashboard 🖼️ | Integrated (file stored once in the UserBot's Saved Messages; ≤ 20 MB bot download limit) | `test_media_replacement_and_fallback` |
| Enable / disable / remove / preview | none | remove all | dashboard | Integrated | `test_database_x10.py::test_media_replacement_crud`, wizard test |
| Preserve caption; expired reference fallback; never break forwarding | — | partial | `send_copy`, `_send_file` | Integrated | `test_expired_file_reference_is_refreshed_once` |

### 2.5 Buttons (prompt §6)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Source buttons: keep / links / both / remove | keep + links (crashed on new Telethon) | off / link | `build_buttons`, `src_buttons` | Integrated | `test_source_buttons_modes_and_custom_buttons` |
| Custom destination buttons: add, edit, delete, delete-all, reorder, rows | none | `[label, url]` list | `custom_buttons` table, dashboard 🔘 | Integrated (max 20, two per row, URL validation) | `test_custom_buttons_crud_move_and_limits`, `test_button_management_through_callbacks` |
| Callback buttons never copied as dead buttons | passed through | — | `_source_markup_rows` | Integrated | same |
| Both Telethon TL schemas (≥ 1.41 `KeyboardInlineButton`, older `KeyboardButtonUrl`) | broken on ≥ 1.41 | — | `textproc._button_url` | Integrated | `test_format_inline_buttons_both_schemas` |

### 2.6 Delay & queues (prompt §7)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Per-route delay 0–300 s, FIFO, bounded queue, cancel on pause | none | `asyncio.sleep` in handler | `modules/scheduler.py` | Integrated | `test_scheduler_fifo_delay_and_isolation`, `test_delayed_route_goes_through_scheduler` |
| FloodWait re-queue without blocking other targets | slept in loop | raised | `_handle_flood`, scheduler retries (≤ 3) | Integrated | `test_floodwait_on_one_target_does_not_block_others`, `test_scheduler_retries_floodwait_with_cap` |
| Backpressure | none | — | queue max 200 / route, drops counted as skipped | Integrated | `test_queue_full_drops_and_counts` |

### 2.7 History cloning (prompt §8)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Copy N recent messages through the route pipeline, albums regrouped, transforms/filters/replacement applied | none | `engine.clone` | `modules/history_clone.py`, `history_jobs` table | Integrated | `test_history_job_copies_with_transforms_and_dedup` |
| Progress, stop, resume (checkpoint), error report, no duplicates, API pacing | none | partial | job rows + dashboard progress message | Integrated (max 2 concurrent jobs, 20-message batches, 0.8 s gap) | `test_history_job_stop_and_resume`, `test_history_job_reports_failures_and_paused_route` |

### 2.8 Synchronization (prompt §9)

| Feature | Previous | BASE | New location | Status | Tests |
|---|---|---|---|---|---|
| Edit sync with transforms, header/footer, buttons rebuilt, media change | buttons stripped | partial | `modules/sync.py` | Integrated | `test_edit_sync_*` |
| Delete sync, multiple targets, mapping cleanup, partial failure | yes | yes | `modules/sync.py` | Integrated | `test_delete_sync_multiple_targets_and_cleanup` |
| Reply sync | yes (always) | yes | toggle `sync.reply` | Integrated | `test_reply_mapping_and_sync_reply_toggle` |
| Pin / unpin / unpin-all sync | none | best effort | `pin_sync_handler` (on by default, per-route toggle) | Integrated | `test_pin_sync_new_pin_unpin_and_unpin_all` |
| Reaction sync incl. custom emoji, toggle | emoji only | — | `reaction_sync_handler` | Integrated | `test_reaction_sync_standard_and_custom` |
| Message mapping integrity | PK per target | per rule | unchanged schema + reverse index | Integrated | migration test |

### 2.9 Routing management & dashboard (prompt §11–12)

Routes list (paginated) · hub · forwarding · filters (media types, keywords, senders, conditions) · text & formatting · buttons · synchronization · media replacement · history cloning · statistics · duplicate / reset / delete with confirmation · main-menu Statistics. Every control renders only when implemented; `tests/test_dashboard.py` asserts that every rendered button resolves to a registered handler and that every handler is reachable from a screen.

### 2.10 Deliberately not integrated

| BASE feature | Reason |
|---|---|
| Aiogram control bot, account pool, assignments, special accounts | Incompatible with TeleFlow's single UserBot architecture (prompt §1, §20) |
| Premium / trial / plans / UPI payments, staff roles, service bots | Subscription infrastructure — not part of TeleFlow's product |
| Posting as a bot ("mode: bot") | TeleFlow posts as the UserBot; its Assistant Bot cannot post into channels it does not admin |
| Button colours / premium-emoji button icons | Aiogram-specific API; Telethon's `Button.url` exposes no style field in 1.46 |
| Editable UI templates / start-menu customisation | Cosmetic, tied to BASE's HTML styling layer |
| AI rewrite / translation / OCR / summarisation | External services; excluded by the prompt |

## 3. Modified files report

### Added (new functionality)

| File | Why |
|---|---|
| `database/extensions.py` | X10 tables, settings storage, buttons, media replacement, jobs, stats, migrations, backup/restore — SQLite + MongoDB |
| `modules/route_config.py` | `RouteConfig` + cache: one load per route, invalidated on every write (replaces ~17 config reads per message) |
| `modules/filters.py` | keyword / sender / presence filters |
| `modules/media_types.py` | precise kind detection |
| `modules/textproc.py` | canonical text pipeline (entity-aware link ops, bold, caps, fonts, URL validation, both button schemas) |
| `modules/scheduler.py` | bounded per-route delay queues, FloodWait re-queue |
| `modules/loop_guard.py` | origin-chain loop prevention (chain routing enabled) |
| `modules/media_replace.py` | replacement files via Saved Messages, fresh-reference resolution |
| `modules/history_clone.py` | resumable history-copy jobs |
| `modules/stats.py` | buffered per-route statistics |
| `core/safe_regex.py` | regex validation + hard timeout |
| `core/db_async.py` | `db_call`: synchronous DB work off the event loop |
| `assistant/x10_dashboard.py` | dashboard sections (dispatch table of handlers, pure view functions) |
| `assistant/x10_conversation.py` | dashboard wizards |
| `commands/routes.py` | `.pause .resume .mode .delay .clone .stats` |
| `.env.example` | documented environment variables |
| `tests/*` (13 files) + `tests/bench/` | 120 automated tests + the benchmark used in §5 |
| `INTEGRATION_REPORT.md` | this report |

### Modified

| File | Change |
|---|---|
| `modules/forwarder.py` | Rewritten around `RouteConfig`: filters, mode, delay scheduler, chain-aware loop guard, source-button modes, custom buttons, media replacement, stats, FileReference refresh, long-caption split, URL-only source buttons, bounded album buffer, duplicate-event suppression. All public names kept (`apply_text_transformations`, `utf16_len`, `serialize_entities`, `copy_message`, `process_media_group`, `register`, `_mark_forwarded_message`, `_is_loop_message`…). Private message content no longer logged at INFO. |
| `modules/sync.py` | Per-route toggles, buttons rebuilt on edit, media-change detection, pin sync, custom-emoji reactions, `MessageIdInvalid` handling, off-loop DB calls |
| `database/database.py` | `MEDIA_FILTER_COLUMNS` +6 kinds (SELECT built from the list), X10 migration hook, Mongo index hook, WAL pragma, backup collection list, restore of new columns/collections (old backups never wipe X10 data), extended SQLite→Mongo migration |
| `assistant/menu.py` | 🛣️ Routes & Settings, 📈 Statistics entries |
| `assistant/media_filter_menu.py` | 13 toggles, back links to X10 filters and link details |
| `assistant/callbacks.py` | cache invalidation after every callback; super-user management owner-only (closes a privilege-escalation gap; matches `/add_user`) |
| `assistant/regex_conversation.py` | guarded regex validation, cache invalidation |
| `assistant/db_dashboard.py` | X10 counts, X10 collections in manual + daily backups, SQLite JSON export with every column (entity columns were dropped before) |
| `commands/transform.py`, `commands/channel_manager.py` | guarded regex validation, cache invalidation after writes |
| `commands/help.py` | new commands documented |
| `commands/restore.py` | obsolete imports removed |
| `requirements.txt` | `regex` added (hard regex timeout) |
| `README.md`, `DOCUMENTATION.md` | features now describe the implemented system; X10 section, dashboard map, settings reference, new tables |

### Removed

| File | Why |
|---|---|
| `modules/forwarder.py.backup`, `.backup2`, `.backup3`, `modules/sync.py.backup`, `.backup2` | stale editor backups shipped in the archive (never loaded by the loader) |

Untouched on purpose: `bot.py`, `loader.py`, `login.py`, `core/client.py`, `core/permissions.py`, `core/utils.py`, `config.py`, `Dockerfile`, `Procfile.txt`, `heroku.yml`, `app.json`, `deploy_to_heroku.sh`, `runtime.txt`, `start.txt`, `.gitignore`, `LICENSE`, `data/userbot.db`, logs.

## 4. Database migration report

* **New tables / collections:** `route_settings`, `custom_buttons`, `media_replacements`, `history_jobs`, `route_stats`, `schema_migrations` (SQLite); MongoDB additionally uses a `counters` collection for integer ids.
* **New columns (SQLite):** `media_filters.document, voice, video_note, poll, contact, location` — `INTEGER DEFAULT 1` so every existing row keeps allowing every kind (legacy behaviour).
* **Indexes:** `custom_buttons(source_id, target_id, position)`, `history_jobs(source_id, target_id, id)`, `message_map(target_id, target_msg_id)`; unique indexes on every new MongoDB key.
* **Process:** `database.database.init_db()` → `_create_sqlite_schema()` → `extensions.sqlite_migrate()` (SQLite) or `extensions.ensure_mongo_indexes()` (MongoDB). All statements are `CREATE … IF NOT EXISTS` / guarded `ALTER TABLE`; the version row is written with `INSERT OR IGNORE`. Re-running is a no-op.
* **Backward compatibility:** no legacy table is dropped, renamed or rewritten. A pre-X10 database keeps working with the new code (verified on the real `data/userbot.db` shipped in the archive: 8 tables, row counts and rule rows identical before/after) and the old code keeps working on a migrated database (it ignores the extra tables/columns).
* **Rollback:** deploy the previous release; the extra tables/columns are inert. To remove them: `DROP TABLE route_settings, custom_buttons, media_replacements, history_jobs, route_stats, schema_migrations` (SQLite ≥ 3.35 supports `ALTER TABLE … DROP COLUMN` for the six added columns). A pre-X10 backup restored with the old code recreates the legacy schema exactly.
* **Backup / restore:** manual and daily backups now include every X10 collection; restoring a backup that lacks them leaves the X10 data untouched. SQLite backups are JSON exports with every column (so they restore on either backend).
* **Parity:** every new function is tested on SQLite and on a mocked MongoDB (`mongomock`). A **real MongoDB server was not available in this environment** — the MongoDB path is verified against the pymongo API surface via mongomock only.

## 5. Performance report

Measured with `tests/bench/bench.py` (`python3 tests/bench/bench.py <tree> orig|new [messages]`) (same in-memory fake Telegram client, 2 targets, SQLite on local disk, 300 text messages with a bold entity, regex + replacement + header configured; auto-react off). Numbers are from this sandbox and will differ in absolute terms elsewhere — the *ratios* are what matter.

| Metric | Original | Upgraded | Note |
|---|---|---|---|
| Database calls per message | 19.0 (17 configuration reads + 2 mapping writes) | **2.0** (0 configuration reads + 2 mapping writes) | `is_regex_enabled` alone ran 6× per message in the original |
| Handler latency, median | 2.84 ms | **1.42 ms** | −50 % |
| Handler latency, p95 | 3.09 ms | 2.58 ms | mapping writes now run off-loop (thread hop) |
| First message after start | 4.14 ms | 9.24 ms | one-time cache + thread-pool warm-up |
| Text pipeline, 4 096 chars / 50 entities | 0.572 ms | 0.609 ms | +6 % — timeout-protected regex engine |

Other changes by design (not separately timed): zero-delay routes never touch a queue; a FloodWait or delay on one target no longer blocks the others; regex work is bounded by a 1.5 s hard timeout; statistics add no per-message write (flushed every 30 s or 50 events); history copying runs in the background in 20-message batches with a 0.8 s gap and never holds a whole history in memory.

## 6. Testing report

Command: `python3 -m pytest tests/` — **120 passed, 0 failed, 0 errors** (Python 3.12.16, Telethon 1.46.0, pytest 9.0.2, mongomock 4.3.0).

| Category | Tests | Result |
|---|---|---|
| Python compilation (`python -W error -m compileall`) | whole project | ✅ no warnings |
| Engine end-to-end (`test_forwarder.py`) | 22 | ✅ copy/forward modes, chain vs loop, filters, buttons, replacement, albums, FloodWait isolation, delay, mapping, errors, both link/sender/condition filters |
| Synchronization (`test_sync.py`) | 6 | ✅ edit (text, entities, buttons, media change, toggle), delete, pin/unpin/unpin-all, reactions |
| History cloning (`test_history_clone.py`) | 4 | ✅ transforms, dedup, stop/resume, failure report, paused route, concurrency cap |
| Database (`test_database_x10.py`) | 31 (SQLite + mocked MongoDB) | ✅ settings, buttons, replacement, jobs, stats, loop check, duplicate, delete, backup/restore, migration on the real original database |
| Text pipeline (`test_textproc.py`) | 22 | ✅ incl. differential test against the original implementation and the fixed separator bug |
| Filters / regex guard / scheduler / loop guard | 17 | ✅ incl. catastrophic pattern timeout |
| Plugin loader (`test_loader.py`) | 4 | ✅ every command / module / assistant plugin imports and registers; no feature is silently disabled at startup |
| Dashboard (`test_dashboard.py`) | 14 | ✅ every button resolves, every handler reachable, callback data ≤ 64 bytes, back navigation, pagination, empty states, unauthorized rejected, owner-only super users, persistence, confirmations, wizards |
| **Live Telegram integration** | — | ⚠️ **not performed** (no credentials in this environment). All Telegram interaction is simulated by `tests/fakes.py`. |
| **Real MongoDB server** | — | ⚠️ **not performed** (mongomock only). |
| Memory profiling | — | ⚠️ not measured (no long-running soak test). |

Security checks covered: unauthorized callback/message rejection (owner + super users), owner-only super-user management, URL validation for buttons, regex validation, integer validation of callback payloads, no secrets in logs, private message text no longer logged at INFO.

## 7. Deployment instructions

**Installation / upgrade**

1. Back up: dashboard → ▣ DB Dashboard → ⇈ Backup to Saved Msgs (or copy `data/userbot.db`).
2. Replace the project files with this release (keep your `.env`, `data/`, `logs/`).
3. `pip install -r requirements.txt` (one new dependency: `regex`).
4. Start as before: `python3 bot.py` (Heroku/Procfile, Dockerfile and `heroku.yml` are unchanged).

**Environment variables:** none new or renamed. `.env.example` documents the existing ones. Optional constants (`ROUTE_QUEUE_SIZE`, `MAX_DELAY`, `MAX_CLONE`, `MAX_BUTTONS`, `REGEX_TIMEOUT`) live in code.

**Database migration:** automatic on first start, idempotent, additive. The log line `SQLite schema is up to date (migration version 1)` confirms it. MongoDB needs no migration; indexes are created at start.

**Rollback:** restore the previous release and, if desired, the backup taken in step 1. The X10 tables/columns can stay (the old code ignores them); see §4 for explicit removal.

**After upgrading:** open the Assistant Bot → ◆ Manage Routes. Existing routes appear with their original behaviour (copy mode, no delay, source buttons kept + linked); edit/delete/reply/reaction sync stay on and **pin mirroring is now on by default** (migration v2, see §8). Configure new features per route as needed.


---

## 8. Bug-fix release (sync and link replacement)

| # | Issue | Root cause | Fix | Files |
|---|---|---|---|---|
| 1 | Deleted source message not deleted in the target | The plain path worked when a mapping existed, but (a) a copy still waiting in a delay / FloodWait queue was posted *after* the delete event and could never be deleted, (b) a deletion arriving before the off-loop mapping write was written found no mapping and was dropped, (c) albums were deleted one API call per item, and (d) the original deployment's log shows `modules.sync` once failed to import (`events.MessageReaction`), which silently disabled all sync handlers. | Deleted source ids are remembered (`loop_guard.mark_deleted`) and checked right before any send; queued copies are cancelled (`scheduler.cancel_messages`); the mapping lookup is retried briefly for messages the forwarder just handled; albums are deleted in one batched request per target; permission errors are logged once per hour per target with an actionable reason; optional Telethon names import defensively so one missing class cannot disable the module. | `modules/sync.py`, `modules/loop_guard.py`, `modules/scheduler.py`, `modules/forwarder.py` |
| 2 | Source pin not mirrored | (a) Pin sync was opt-in (default off); (b) Telethon reports `unpin=True` **also for new pins** (`unpin = not pin`), so a new pin was executed as an *unpin*; (c) the pinned ids live in a private attribute (`_pin_ids`), so a single unpin was treated as *unpin all*. | A pin is recognised by the "pinned a message" service message, unpins by the raw update; ids are read from `_pin_ids`/`pin_ids`; pin sync defaults to on with a one-time migration (v2) that switches stored routes to the new default — an explicit "off" chosen afterwards is kept. | `modules/sync.py`, `database/extensions.py`, `assistant/x10_dashboard.py` |
| 3 | Web-link replacement also replaced Telegram links | Telegram tags `https://t.me/…` as a plain URL entity; the classifier assigned every URL entity to "web" without looking at the covered text. | URL entities are classified by the text they cover (text links by their target URL); `telegram.dog` added; `telegra.ph` stays a web link. The three classes (`@mentions`, web, Telegram) are processed independently. | `modules/textproc.py`, `modules/filters.py` |

Tests added/updated for this release: 20 (`tests/test_sync.py`, `tests/test_textproc.py`, `tests/test_database_x10.py`, `tests/test_scheduler_loopguard.py`, `tests/test_forwarder.py`). Pin and delete tests now build their events with Telethon's own `events.ChatAction.build()` / `events.MessageDeleted.build()` so the test cannot assume a different event semantics than the library produces. Suite: **140 passed**.

---

## 9. UI release (dashboard layout, bold small caps, Unicode symbols)

**Scope:** visual changes only. No handler, callback data, database access, command pattern or forwarding/sync logic changed.

| Area | Change | Files |
|---|---|---|
| `/start` | One message instead of two: `commands/start.py` no longer registers its welcome handler when an Assistant Bot exists (the dashboard in `assistant/menu.py` owns `/start`). Without a `BOT_TOKEN` there is no dashboard, so the welcome text still answers. | `commands/start.py`, `assistant/menu.py` |
| Dashboard buttons | 7 → 6 buttons in 3 rows × 2: ◆ Manage Routes (`x10:routes:0`, formerly "Routes & Settings"), ◉ Statistics, ⊕ Join Chat, ⊙ System Status, ♛ Super Users, ▣ DB Dashboard. The "Manage Chats" button (`menu:chats_src`) is removed from the dashboard; its handlers and screens are untouched and the link-details page still opens from a route (✎ Text & Formatting → ¶ Header / Footer). | `assistant/menu.py` |
| Caption ↔ button width | Captions of messages with inline buttons are widened with invisible em spaces to the widest button row (`typography.fit`), applied by `AssistantClient` to every such send/edit of the Assistant Bot. No visible text is added. | `core/typography.py`, `core/client.py` |
| Bold small caps | Installed as the default parse mode of both clients. Telethon's Markdown parser runs first (so `**bold**`, `` `code` ``, links keep working exactly as before); the result is then converted to Unicode small capitals (the same glyphs as the forwarder's "Small caps" style) with a bold entity over everything that is not code. Code, URLs, `@mentions`, `/commands`, e-mails, hashtags, snake_case values and `{literal}` spans in button labels stay byte-exact; every glyph maps 1:1 so entity offsets never move; long messages stay under Telegram's 100-entity ceiling (one bold entity over the whole text instead of many). `unparse` is Telethon's own Markdown, so `message.text` of incoming messages — and with it forwarding and the wizards — is unchanged. Inline button labels (plain text in Telegram) get the small caps only. Forwarded messages are never affected: the forwarder passes an explicit parse mode and entities for every send. | `core/typography.py`, `core/client.py`, all `assistant/*.py` (`Button` import) |
| Unicode symbols | Every decorative emoji in bot-generated text replaced by a plain (non-emoji) Unicode symbol chosen per meaning — ◆ routes/links, ◈ filters/settings, ▣ dashboard, ◉ statistics, ⊙ status, ♛ super users/owner, ♙ user/sender, ☰ channel, ❖ group, ⊕ add/join, ⊘ delete/remove, ⊖ clear all, ⊗ cancel, ↻ refresh, ↺ reset/restore, ◔ in progress, ▸ start/resume/active, ▮▮ pause, ■ stop, ● on, ○ off, ✓ success, ✗ error, ▲ warning, ∅ nothing yet, ✎ text, § regex rules, ¶ header/footer, ▦ media types, ▭ buttons, ❏ media, ⇄ forwarding, ⇌ synchronization, ⇊ clone/download, ⇈ backup/upload, ◄ back/previous, ► next. Kept as data: the Telegram reactions in `modules/auto_react.py` and the font tables in `modules/textproc.py`. | `bot.py`, `core/utils.py`, `commands/*.py`, `assistant/*.py`, `modules/media_types.py` |
| Defect fixed on the way | **DB Dashboard** never opened (`NameError: x10_counts` in `show_db_overview`, introduced by the X10 release). Counts are now computed from the X10 collections; regression test added. | `assistant/db_dashboard.py` |

Tests added: 23 (`tests/test_typography.py`, `tests/test_dashboard.py`). Suite: **163 passed** (two of them compare against the original archive and are skipped when it is not extracted).

Known limits: Telegram has no small-caps or bold formatting for inline button labels, so labels are small caps only. Small caps are Unicode glyphs, not formatting: bot text is no longer case-sensitive searchable or case-preserving when copied (code spans, commands and mentions are untouched). Telegram clients decide the final bubble width; the padding removes the width mismatch but very narrow phones may still shorten long labels, as before. `_single_underscore_` / `*single_asterisk*` italics were never parsed by Telethon's Markdown and are unchanged.


---

## 10. Route hub redesign (message and keyboard)

**Scope:** presentation of one screen — the route hub (`hub_view` / `_summary` in `assistant/x10_dashboard.py`). Callback actions, handlers, database access and all other screens are unchanged.

| Area | Before | After |
|---|---|---|
| Message | 11 labelled lines that wrapped mid-list on phones; mixed separators; raw setting keys (`keep_links`, `nolinks`) | Four sections separated by a light dashed rule (route and status · what is forwarded · how it is delivered · statistics), one short line per setting, consistent `·` separators, human-readable values (`kept + links`, `no links · small caps`, `all on` / `off: pins`), no blank lines |
| Keyboard | 8 rows (two single-button rows plus the back button) | Exactly 13 buttons: six rows of two, then the full-width ◄ Routes button. History Cloning and Delete Route share row 5. Actions and their order: rtpause/rtresume, stats, fwd, flt, txt, btn, sync, mrep, clone, rtdel, rtdup, rtreset, routes:0 |
| Labels | "Text & Formatting" (clipped on narrow phones), "Synchronization", "Duplicate Route" | "Text & Style", "Sync", "Duplicate" |

Tests added: 4 (`tests/test_dashboard.py`). Suite: **167 passed**.

Not changed: the sub-screens (Forwarding, Filters, Text & Style, …) still show the route as one line `☰ source ➜ ◎ target`, which can wrap on narrow phones.
