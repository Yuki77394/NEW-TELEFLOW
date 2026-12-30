# 🚀 TeleFlow

> **A powerful Telegram Channel Automation Platform built with Telethon.**

TeleFlow is a modular, enterprise-ready Telegram UserBot designed to automate channel management, forwarding, copying, synchronization, filtering, and large-scale message distribution.

Unlike traditional Telegram forward bots, TeleFlow is built around a scalable architecture that can evolve into a complete Telegram automation platform with plugins, scheduling, analytics, synchronization, and AI-powered workflows.

---

# ✨ Features

Everything below is implemented and covered by the automated test suite (`tests/`).

## Forwarding engine
* Copy mode (no "Forwarded from" header) **and** native forward mode — per route
* One → One, One → Many, Many → One and Many → Many routing; **chain routing** (A → B → C) with origin-chain loop prevention
* Per-route pause / resume, duplicate, reset, delete (with confirmation), cycle detection on creation
* Per-route posting delay (0–300 s) with bounded FIFO queues — a delay or FloodWait on one target never blocks another
* Precise media kinds: text, photo, video, GIF, document, audio, voice, round video, sticker, poll, contact, location
* Albums: bounded buffering, per-item filtering, grouped send, per-item message mapping
* Inline buttons: keep source URL buttons, turn them into text links, both, or remove; add **custom destination buttons**
* Media replacement per route (photo/video/audio/file… replaced by your own file, stored once in Saved Messages)
* History cloning: copy recent messages through the route's filters and transformations — resumable, duplicate-free, with progress and error report
* FloodWait-aware re-queue, expired-file-reference refresh, long-caption splitting, failures logged with a reason and counted

## Filters
* Keyword whitelist / blacklist, any (OR) / all (AND), case sensitivity, whole-word matching
* Sender whitelist / blacklist (IDs or @usernames)
* Presence conditions: only / none of URLs, Telegram links, inline buttons, captions
* Per-route media-type toggles (13 kinds)

## Text & formatting (Telegram entities preserved, UTF-16 safe)
* Plain replacements with entities, per source or per target
* Regex rules with validation and a hard match timeout (catastrophic patterns cannot hang the bot)
* Link operations: keep / remove / replace @mentions, web links, Telegram links; remove all links
* Header / footer with markdown, premium emoji and `[label](url)` hyperlinks
* Whole-message bold, small caps, `(text).fontname` inline fonts, `{literal}` protection
* Original text removal

## Synchronization (per-route toggles)
* Edits (text, caption, buttons rebuilt, media change detected), deletions, replies, pins (incl. unpin-all), reactions (emoji + custom emoji)

## Platform
* SQLite **and** MongoDB backends with identical behaviour; additive, versioned migrations
* Assistant Bot dashboard: ◆ Manage Routes hub with dedicated screens for every feature, pagination, confirmation dialogs, empty states — rendered in bold small caps with plain Unicode symbols
* Statistics: sent / failed / skipped per route per day, success rates, daily series
* Backup / restore covering legacy and X10 collections; owner-only super-user management
* No new blocking calls on the event loop: route configuration is cached, database work runs off-loop

# 🗺️ Development Roadmap

## Core

* ✅ UserBot Framework
* ✅ Command System
* ✅ Logging
* ✅ Configuration
* ✅ Restart Support

## Forward Engine

* ✅ One → One
* ✅ One → Many
* ✅ Many → One
* ✅ Many → Many

## Automation

* ✅ Forward Mode
* ✅ Copy Mode
* ✅ Delay Queue
* ✅ Retry / FloodWait re-queue
* Scheduler

## Database

* ✅ SQLite & MongoDB
* ✅ Channel Settings
* ✅ Filters
* ✅ Keywords
* ✅ History-copy jobs
* ✅ Statistics

## Filters

* ✅ Keyword Filter
* ✅ Regex Filter
* ✅ Media Filter
* ✅ Blacklist / Whitelist (keywords & senders)

## Synchronization

* ✅ Edit Sync
* ✅ Delete Sync
* ✅ Reply / Pin / Reaction Sync
* ✅ Message Mapping

## Analytics

* ✅ Daily Statistics (weekly/monthly via date range)
* ✅ Success Rate
* ✅ Failed / Skipped Messages

## Enterprise Features

* Async Worker Queue
* Multi Worker Support
* Priority Queue
* Message Cache
* Rate Limiter
* FloodWait Recovery
* Plugin System
* Hot Reload
* Backup & Restore
* JSON Import / Export
* Docker Support
* REST API
* FastAPI Dashboard
* GitHub Actions CI/CD

---

# 📁 Project Structure

```text
teleflow/
│
├── bot.py
├── config.py
├── loader.py
├── requirements.txt
├── .env
├── README.md
├── .gitignore
│
├── core/
├── commands/
├── modules/
├── database/
├── tests/
├── logs/
└── data/
```

---

# 🛠️ Technology Stack

* Python
* Telethon
* SQLite
* asyncio
* python-dotenv
* Logging
* regex (hard regex timeout)
* Docker (Dockerfile included)

---

# 🎯 Vision

TeleFlow is designed to grow from a lightweight Telegram UserBot into a complete Telegram Channel Automation Platform capable of managing multiple channels, synchronizing content, filtering messages, scheduling automation, and supporting future AI-powered workflows.

---

# 📌 Planned Future Features

* Many → Many Forwarding
* Edit & Delete Synchronization
* Smart Filters
* AI-Based Content Processing
* Scheduled Forwarding
* Web Dashboard
* Multi-Account Support
* Plugin Marketplace
* Analytics Dashboard
* REST API
* Docker Deployment
* Cloud Hosting
* Enterprise Automation

---

# 🤝 Contributing

Contributions, feature requests, and improvements are welcome. Feel free to fork the repository, open issues, or submit pull requests.

---

# 📄 License

This project is released under the MIT License.
