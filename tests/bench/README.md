# Hot-path benchmark

`python3 bench.py <teleflow-tree> orig|new [messages]`

Runs the live NewMessage handler of a TeleFlow tree against an in-memory fake
Telegram client (2 targets, header + replacement + regex configured) and prints
database calls per message, handler latency (median / p95 / first message) and
the text-pipeline time for a 4 096-character message with 50 entities.

`orig` is the unmodified TELEFLOW release, `new` this release. The numbers in
INTEGRATION_REPORT.md §5 were produced with 300 messages each.
