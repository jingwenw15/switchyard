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

Each laptop uses its own OpenCode sessions and saves its own categories, pins, notes, and archive. For a one-time move to a fresh checkout, stop Switchyard on both machines and privately copy the `.switchyard` directory into the new checkout before starting it. If the OpenCode database path differs, select it under **Add sessions → OpenCode database**. Organizer entries match sessions by ID. Resuming a session requires access to the OpenCode environment that owns it.

## Add sessions

Choose **Add sessions**, then select a source.

- **Session link** saves a URL from the local OpenCode web UI. Give it a title and choose **Open** on its row. Linked sessions reuse one browser tab while Switchyard stays open.
- **OpenCode database** reads the session index in place. Switchyard checks `~/.local/share/opencode/opencode.db` by default and respects `XDG_DATA_HOME` and `OPENCODE_DB`. Enter a different path to remember it. The OpenCode development launcher prints its database path with `opencode-dev debug paths db`. Both the `session` and `session_v2` tables are supported.
- **JSON session list** imports a snapshot. Run `opencode session list --format json > sessions.json` in the project and environment where you use OpenCode. Choose the file or paste the array. Import again to update the same sessions.

## Organize

Use the category selector on a row to assign a category or choose **New category…** to create and assign one in a single step. Search by title, project, agent, note, or category. Use **All categories** to filter the list or find archived sessions.

The **···** menu lets you edit the note shown on the row, pin the session to the top, rename its category, or archive and restore it. Long notes expand in place. Sessions are sorted by recent activity within pinned and unpinned groups. The visible list refreshes every 30 seconds between edits.

**Open** reuses the browser tab for linked sessions. **Resume** opens a connected session in macOS Terminal when a local launcher is available. **Copy command** gives you the command for a session in another terminal. Run it on the machine that owns the session.

## Privacy and configuration

The app binds to IPv4 loopback, bundles its UI assets, and sends no analytics. It reads session metadata from the local index. Titles and recorded activity supply the overview without fetching prompts, messages, or project files. Switchyard keeps its own records in `.switchyard/desk.sqlite`. This is a plaintext SQLite file in a private directory for your OS user.

Options include `--port`, `--db` for the default database, `--state-dir` for a separate organizer, and `--cli` for your launcher. An explicitly saved database path takes precedence over the startup default. Switchyard looks for `opencode` on PATH, then a sibling `../opencode/opencode-dev` launcher.
