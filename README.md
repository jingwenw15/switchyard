# Switchyard

A local session organizer for OpenCode, Claude Code, Codex CLI, and Gemini CLI. Keep sessions from several tools in one list. Each row shows the harness, session title, your note, and the project and last activity when available.

## Start

Clone and start Switchyard on a Mac or Linux laptop with Git and Python 3.9 or newer.

```sh
git clone https://github.com/jingwenw15/switchyard.git
cd switchyard
python3 server.py
```

Open **http://127.0.0.1:4317**. Switchyard uses Python’s standard library and runs directly from the checkout. Stop the server with Ctrl-C. Run `python3 server.py` from the same directory to start it again.

Each laptop discovers its own sessions. Use **Transfer notes** to carry your categories and notes between them. To resume a conversation, its history must be available to the original harness on that machine. For an existing checkout, run `git pull --ff-only` and restart the server.

## Automatically discovered sessions

| Harness | Local source | Resume |
| --- | --- | --- |
| OpenCode | Local SQLite session table | `opencode [project] --session <id>` or the saved web link |
| Claude Code | `~/.claude/projects/` session indexes and top-level journals | `claude --resume <id>` in the project |
| Codex CLI | `~/.codex/state_*.sqlite` and `session_index.jsonl`, with rollout headers as a fallback for older installations | `codex resume --cd <project> <id>` |
| Gemini CLI | `~/.gemini/tmp/*/chats/` journals and legacy JSON sessions | `gemini --resume <id>` in the project |

Switchyard respects `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `CODEX_SQLITE_HOME`, and `GEMINI_CLI_HOME`. For Gemini, the last variable points to the parent of `.gemini`. A session store can be indexed even when its CLI is missing. If a harness has no saved title, its row uses the harness name and a short session ID. You can add a note in the row menu.

## Add sessions

Choose **Add sessions**, then select a source.

- **Session ID** saves a session from any supported harness. Choose its harness, enter the original ID and a title, and optionally supply the absolute project path for the resume command.
- **OpenCode session link** saves a URL from the local OpenCode web UI. Give it a title and choose **Open** on its row. Linked sessions reuse one browser tab while Switchyard stays open.
- **OpenCode database** reads the session index in place. Switchyard checks `~/.local/share/opencode/opencode.db` by default and respects `XDG_DATA_HOME` and `OPENCODE_DB`. Enter a different path to remember it. The OpenCode development launcher prints its database path with `opencode-dev debug paths db`. Both the `session` and `session_v2` tables are supported.
- **JSON session list** imports a snapshot. Run `opencode session list --format json > sessions.json` in the project and environment where you use OpenCode. Choose the file or paste the array. Import again to update the same sessions. For the other tools, each row accepts `harness` (`claude`, `codex`, or `gemini`), `id` (the native session UUID), `title`, and optional `directory` and `updated` (Unix milliseconds).

## Organize

Use the category selector on a row to assign a category or choose **New category…** to create and assign one in a single step. Search by title, harness, project, agent, note, or category. The **All sessions** menu filters by category or harness and includes an archived view.

The **···** menu lets you edit the note shown on the row, pin the session, rename its category, or archive and restore it. Long notes expand in place. Sessions marked **Needs reply** come first, followed by your other sessions. Within each group, pins come first and recent activity breaks ties. The visible list refreshes its session metadata every 30 seconds between edits.

The row menu provides the original harness's resume command and, when available, a way to open its native client.

## Reply in a session

Click a session title or **Chat**. Switchyard displays the recent user and assistant messages in a scrollable conversation. Select text, copy a whole message or a fenced code block, or use **Edit & resend** on an earlier prompt to bring it into the reply box as an editable draft. Sending appends a new message to the original conversation. Your draft stays in memory if you return to the list before sending.

- OpenCode sends messages and permission/form replies to the local session API. Switchyard discovers its running service or starts a local service for the selected database when you send a message.
- Codex CLI resumes the original thread with Codex App Server and displays command, file, permission, and user-input requests from that client. [Codex App Server](https://developers.openai.com/codex/app-server)
- Claude Code and Gemini CLI read their local session journals and send the next prompt using their native headless resume commands with default approval modes. For interactive authorization that those modes cannot complete, open the original tool from the row menu. [Claude Code CLI](https://code.claude.com/docs/en/cli-reference), [Gemini CLI](https://geminicli.com/docs/cli/cli-reference/)
- Sessions imported without accessible history can still be resumed using their original commands or saved web links.

Conversations refresh while open. Use one active client per session when sending replies. Switchyard retains recent messages in memory for display and does not create a separate conversation history.

## Needs reply

Live reply detection covers OpenCode and approval requests from Codex conversations started in Switchyard. Other sessions sort by pin and recency. Switchyard checks the running local OpenCode service every five seconds while the list is visible and you are between edits. A pending form or permission request raises its session to the top of the current view. Answer from the conversation panel or in the original tool. The badge clears once that session has no outstanding requests. Ordinary assistant messages still sort by recent activity.

Current OpenCode releases register their local service under `$XDG_STATE_HOME/opencode` (usually `~/.local/state/opencode`). Switchyard discovers `service.json` and the development checkout’s `service-local.json`, then checks each loaded project. It uses the service’s registered password in memory if authentication is enabled. Only pending session IDs reach the browser. The footer reports when live requests are offline or a check fails. [OpenCode API](https://opencode.ai/docs/api)

For a standalone server, start Switchyard with its actual address, for example `python3 server.py --opencode-url http://127.0.0.1:4096`. Password-protected standalone servers can use `OPENCODE_SERVER_PASSWORD` and optionally `OPENCODE_SERVER_USERNAME` in Switchyard’s environment. Legacy servers exposing `/permission` and `/question` report requests for their default project. A session on another computer needs a local connection to its owning service, such as a loopback port forward.

## Transfer notes and categories

1. On the first laptop, open **Transfer notes → Export notes and categories**. The plaintext JSON contains category names and colors, notes, assignments, and their session IDs. Titles, project paths, server addresses, credentials, and conversations are excluded.
2. Move the file privately to the other laptop. Choose **Transfer notes** and select the file. By default, import fills empty fields and preserves local edits. Select **Use incoming notes and categories** if you want nonempty values from the file to take precedence.
3. Click **Import notes**. Matching sessions display their notes and categories immediately. You can also import first and add the matching sessions later. Categories match by name. Existing colors, pins, and archive settings are preserved. Reimporting the same file does not duplicate sessions or categories.

## Privacy and configuration

The app binds to IPv4 loopback, bundles its UI assets, and sends no analytics. Session discovery opens each harness’s local store read-only. Some harnesses keep titles and project metadata in the same files as chat messages. The list reads session metadata. Conversation text is read on demand and displayed locally. Switchyard keeps transcripts and message drafts out of its organizer database. Replies are delivered through the installed harness, which uses its configured model provider. A harness-generated title can contain text from a prompt. Switchyard makes loopback requests for outstanding OpenCode permissions and forms. Switchyard keeps its organizer records in `.switchyard/desk.sqlite`, a plaintext SQLite file in a private directory for your OS user.

Options include `--port`, `--db` for the default database, `--state-dir` for a separate organizer, and `--cli` for your OpenCode launcher. An explicitly saved database path takes precedence over the startup default. Switchyard looks for `opencode` on PATH, then a sibling `../opencode/opencode-dev` launcher.
