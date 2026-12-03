# Switchyard

A local session list for OpenCode. Each row shows the session title, note, project, and last activity. Connected databases can also supply the agent, run status, and number of files changed.

## Start

Clone and start Switchyard on a Mac or Linux laptop with Git and Python 3.9 or newer.

```sh
git clone https://github.com/jingwenw15/switchyard.git
cd switchyard
python3 server.py
```

Open **http://127.0.0.1:4317**. Switchyard uses Python’s standard library and runs directly from the checkout. Stop the server with Ctrl-C. Run `python3 server.py` from the same directory to start it again.

Each laptop uses its own OpenCode sessions. Use **Transfer notes** to carry your organization between them. Resuming a session requires access to the OpenCode environment that owns it.

## Add sessions

Choose **Add sessions**, then select a source.

- **Session link** saves a URL from the local OpenCode web UI. Give it a title and choose **Open** on its row. Linked sessions reuse one browser tab while Switchyard stays open.
- **OpenCode database** reads the session index in place. Switchyard checks `~/.local/share/opencode/opencode.db` by default and respects `XDG_DATA_HOME` and `OPENCODE_DB`. Enter a different path to remember it. The OpenCode development launcher prints its database path with `opencode-dev debug paths db`. Both the `session` and `session_v2` tables are supported.
- **JSON session list** imports a snapshot. Run `opencode session list --format json > sessions.json` in the project and environment where you use OpenCode. Choose the file or paste the array. Import again to update the same sessions.

## Organize

Use the category selector on a row to assign a category or choose **New category…** to create and assign one in a single step. Search by title, project, agent, note, or category. Use **All categories** to filter the list or find archived sessions.

The **···** menu lets you edit the note shown on the row, pin the session, rename its category, or archive and restore it. Long notes expand in place. Sessions marked **Needs reply** come first, followed by your other sessions. Within each group, pins come first and recent activity breaks ties. The visible list refreshes its session metadata every 30 seconds between edits.

**Open** reuses the browser tab for linked sessions. **Resume** opens a connected session in macOS Terminal when a local launcher is available. **Copy command** gives you the command for a session in another terminal. Run it on the machine that owns the session.

## Needs reply

Switchyard checks the running local OpenCode service every five seconds while the list is visible and you are between edits. A pending form or permission request raises its session to the top of the current view. Answer in OpenCode. The badge clears once that session has no outstanding requests. Ordinary assistant messages still sort by recent activity.

Current OpenCode releases register their local service under `$XDG_STATE_HOME/opencode` (usually `~/.local/state/opencode`). Switchyard discovers `service.json` and the development checkout’s `service-local.json`, then checks each loaded project. It uses the service’s registered password in memory if authentication is enabled. Only pending session IDs reach the browser. The footer reports when live requests are offline or a check fails. [OpenCode API](https://opencode.ai/docs/api)

For a standalone server, start Switchyard with its actual address, for example `python3 server.py --opencode-url http://127.0.0.1:4096`. Password-protected standalone servers can use `OPENCODE_SERVER_PASSWORD` and optionally `OPENCODE_SERVER_USERNAME` in Switchyard’s environment. Legacy servers exposing `/permission` and `/question` report requests for their default project. A session on another computer needs a local connection to its owning service, such as a loopback port forward.

## Transfer notes and categories

1. On the first laptop, open **Transfer notes → Export notes and categories**. The plaintext JSON contains category names and colors, notes, assignments, and their session IDs. Titles, project paths, server addresses, credentials, and conversations are excluded.
2. Move the file privately to the other laptop. Choose **Transfer notes** and select the file. By default, import fills empty fields and preserves local edits. Select **Use incoming notes and categories** if you want nonempty values from the file to take precedence.
3. Click **Import notes**. Matching sessions display their notes and categories immediately. You can also import first and add the matching sessions later. Categories match by name. Existing colors, pins, and archive settings are preserved. Reimporting the same file does not duplicate sessions or categories.

## Privacy and configuration

The app binds to IPv4 loopback, bundles its UI assets, and sends no analytics. It reads session metadata from the local index and makes read-only loopback requests for outstanding permissions and forms. Request text is discarded in memory. Switchyard keeps its organizer records in `.switchyard/desk.sqlite`, a plaintext SQLite file in a private directory for your OS user.

Options include `--port`, `--db` for the default database, `--state-dir` for a separate organizer, and `--cli` for your launcher. An explicitly saved database path takes precedence over the startup default. Switchyard looks for `opencode` on PATH, then a sibling `../opencode/opencode-dev` launcher.
