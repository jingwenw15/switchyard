"use strict";

const $ = id => document.getElementById(id);
const dialog = $("dialog");
const harnessNames = { opencode: "OpenCode", claude: "Claude Code", codex: "Codex CLI", gemini: "Gemini CLI" };
const activityLabels = {
  running: "Running", succeeded: "Last run finished", failed: "Last run failed",
  interrupted: "Last run interrupted", idle: "Idle",
};
let desk = { sessions: [], collections: [], source: {} };
let example = false;
let filter = "all";
let requestVersion = 0;
let webTab, toastTimer, opener;
let waiting = new Set(), liveStatus = "", checkingRequests = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, className, action) {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function option(value, label) {
  const node = el("option", "", label);
  node.value = value;
  return node;
}

function field(label, control) {
  const node = el("label", "field", label);
  node.append(control);
  return node;
}

function notice(message) {
  clearTimeout(toastTimer);
  $("notice").textContent = message;
  toastTimer = setTimeout(() => { $("notice").textContent = ""; }, 3000);
}

function problem(message) {
  $("problem").textContent = message;
  $("problem").hidden = !message;
}

async function api(path, body, signal) {
  const options = { headers: { "X-Switchyard": "desk" }, cache: "no-store", signal };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try { response = await fetch("/api/" + path, options); }
  catch { throw Error("Cannot reach Switchyard. Check that the local server is running."); }
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "The request failed.");
  return result;
}

async function reload() {
  if (example) return;
  const version = ++requestVersion;
  const result = await api("desk");
  if (version !== requestVersion || example) return;
  desk = result;
  render();
}

function updated(s) { return s.lastActivity || s.updated || 0; }
function needsReply(s) { return example ? Boolean(s.needsReply) : waiting.has(s.id); }

async function refreshRequests() {
  if (checkingRequests || !canRefresh()) return;
  checkingRequests = true;
  let result;
  try { result = await api("attention"); }
  catch { result = { pending: [], status: "unavailable" }; }
  finally { checkingRequests = false; }
  if (!canRefresh()) return;
  const next = new Set(result.pending);
  const changed = liveStatus !== result.status || next.size !== waiting.size || [...next].some(id => !waiting.has(id));
  waiting = next; liveStatus = result.status;
  if (changed && $("results").getAttribute("aria-busy") === "false") render();
}

function relativeTime(ms) {
  const minutes = Math.max(0, Math.floor((Date.now() - ms) / 60000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return minutes + "m ago";
  if (minutes < 1440) return Math.floor(minutes / 60) + "h ago";
  if (minutes < 10080) return Math.floor(minutes / 1440) + "d ago";
  return new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function categoryOf(s) { return desk.collections.find(c => c.id === s.collection); }

function resetFilters() {
  filter = "all";
  $("search").value = "";
}

// Keep focus on the same row action after a save or periodic refresh.
function focusKey(node) {
  return !node?.dataset?.control ? null : [node.closest("li").dataset.session, node.dataset.control];
}

function restore(key) {
  if (!key) return;
  const row = [...$("results").querySelectorAll("li")].find(n => n.dataset.session === key[0]);
  (row?.querySelector('[data-control="' + key[1] + '"]') || $("filter")).focus({ preventScroll: true });
}

function render() {
  const focused = focusKey(document.activeElement);
  const archived = desk.sessions.filter(s => s.stage === "archive").length;
  $("title").textContent = example ? "Example sessions" : "Sessions";
  $("leave").hidden = !example;
  $("desk-footer").hidden = example;
  const status = $("live-status");
  status.textContent = ({connected: "OpenCode live requests connected", offline: "OpenCode live requests offline",
    unavailable: "Some OpenCode requests could not be checked"})[liveStatus] || "";
  status.hidden = !desk.sessions.some(s => s.harness === "opencode") && liveStatus === "offline";
  status.title = "Switchyard checks your local OpenCode service for pending approvals and questions.";
  $("add").hidden = example;
  $("toolbar").hidden = !desk.sessions.length;
  $("filter").replaceChildren(option("all", "All sessions"), option("unfiled", "Uncategorized"),
    ...desk.collections.map(c => option(c.id, c.name)));
  const harnesses = el("optgroup");
  harnesses.label = "Harness";
  for (const [key, label] of Object.entries(harnessNames)) {
    if (desk.sessions.some(s => s.harness === key && s.stage !== "archive")) harnesses.append(option("harness:" + key, label));
  }
  if (harnesses.childElementCount) $("filter").append(harnesses);
  if (archived || filter === "archive") $("filter").append(option("archive", "Archived (" + archived + ")"));
  if (![...$("filter").options].some(o => o.value === filter)) filter = "all";
  $("filter").value = filter;
  const query = $("search").value.trim().toLocaleLowerCase();
  const visible = desk.sessions.filter(s => {
    if ((filter === "archive") !== (s.stage === "archive")) return false;
    if (filter === "unfiled" && s.collection) return false;
    if (filter.startsWith("harness:")) {
      if (s.harness !== filter.slice(8)) return false;
    } else if (!["all", "archive", "unfiled"].includes(filter) && s.collection !== filter) return false;
    return [s.title, s.note, s.directory, s.agent, s.id, harnessNames[s.harness], categoryOf(s)?.name,
      needsReply(s) ? "Needs reply" : activityLabels[s.activity]]
      .some(value => value?.toLocaleLowerCase().includes(query));
  }).sort((a, b) => Number(needsReply(b)) - Number(needsReply(a)) || Number(b.pinned) - Number(a.pinned)
    || updated(b) - updated(a) || a.title.localeCompare(b.title));
  if (visible.length) {
    const list = el("ul", "sessions");
    visible.forEach(s => list.append(sessionRow(s)));
    $("results").replaceChildren(list);
  } else {
    const empty = el("div", "empty");
    if (!desk.sessions.length) {
      empty.append(el("h2", "", "No sessions yet"),
        el("p", "", "Start a session in OpenCode, Claude Code, Codex CLI, or Gemini CLI, or add one by ID."),
        button("Try example sessions", "link", startExample));
    } else {
      const allArchived = !query && filter === "all" && archived === desk.sessions.length;
      empty.append(el("h2", "", allArchived ? "All sessions are archived" : "No matching sessions"),
        button(allArchived ? "View archived sessions" : "Show all sessions", "link", () => {
          resetFilters();
          if (allArchived || archived === desk.sessions.length) filter = "archive";
          render();
        }));
    }
    $("results").replaceChildren(empty);
  }
  $("results").setAttribute("aria-busy", "false");
  problem([desk.source.status === "error" && desk.source.problem, ...(desk.sourceIssues || [])].filter(Boolean).join(" "));
  if (!dialog.open) restore(focused);
}

function sessionRow(s) {
  const row = el("li", "session");
  row.dataset.session = s.id;
  const info = el("div");
  const name = el("h2", "session-name");
  if (s.pinned) {
    const star = el("span", "pinned", "★");
    star.setAttribute("aria-label", "Pinned"); name.append(star);
  }
  const title = button(s.title, "session-title", () => openConversation(s));
  title.dataset.control = "title";
  name.append(title);
  info.append(name);
  if (s.note) {
    if (s.note.length > 180 || s.note.split("\n").length > 3) {
      const note = el("details", "note");
      const preview = s.note.slice(0, 160).split("\n").slice(0, 2).join(" ").trimEnd();
      const summary = el("summary");
      summary.append(el("span", "preview", preview + "…"), el("span", "collapse", "Collapse note"));
      note.append(summary, el("div", "", s.note));
      info.append(note);
    } else info.append(el("p", "note", s.note));
  }
  const meta = el("div", "meta");
  if (needsReply(s)) meta.append(el("span", "activity waiting", "Needs reply"));
  else if (activityLabels[s.activity]) meta.append(el("span", "activity " + s.activity, activityLabels[s.activity]));
  meta.append(el("span", "", harnessNames[s.harness] || "OpenCode"));
  if (s.directory) {
    const path = el("span", "", s.directory.split(/[/\\]/).filter(Boolean).pop() || s.directory);
    path.title = s.directory; meta.append(path);
  }
  if (s.agent) meta.append(el("span", "", s.agent + " agent"));
  if (Number.isInteger(s.files) && s.files > 0) meta.append(el("span", "", s.files + (s.files === 1 ? " file changed" : " files changed")));
  if (updated(s)) {
    const date = new Date(updated(s));
    const time = el("time", "", relativeTime(updated(s)));
    time.dateTime = date.toISOString(); time.title = date.toLocaleString(); meta.append(time);
  }
  info.append(meta);
  const controls = el("div", "controls");
  controls.append(categoryPicker(s));
  const chat = button("Chat", "open", () => openConversation(s));
  chat.dataset.control = "chat";
  chat.setAttribute("aria-label", "Open conversation · " + s.title);
  controls.append(chat);
  controls.append(rowMenu(s));
  row.append(info, controls);
  return row;
}

function categoryPicker(s) {
  const label = el("label", "category " + (categoryOf(s)?.color || ""));
  const select = el("select");
  select.dataset.control = "category";
  select.setAttribute("aria-label", "Category for " + s.title);
  select.append(option("", "Uncategorized"), ...desk.collections.map(c => option(c.id, c.name)), option("+", "New category…"));
  select.value = s.collection || "";
  select.onchange = async () => {
    const next = select.value;
    select.value = s.collection || "";
    if (next === "+") { editCategory(null, s); return; }
    select.disabled = true;
    try { await updateSession(s, { collection: next || null }); }
    catch (err) { problem(err.message); }
    finally { select.disabled = false; }
  };
  label.append(select); return label;
}

function rowMenu(s) {
  const details = el("details", "more");
  const trigger = el("summary", "", "···");
  trigger.dataset.control = "more";
  trigger.setAttribute("aria-label", "More actions for " + s.title);
  trigger.title = "More actions";
  const list = el("div", "menu");
  function add(label, action) {
    list.append(button(label, "", async () => {
      details.open = false; trigger.focus();
      try { await action(); } catch (err) { problem(err.message); }
    }));
  }
  add(s.note ? "Edit note" : "Add note", () => editNote(s));
  add(s.pinned ? "Unpin" : "Pin to top", () => updateSession(s, { pinned: !s.pinned }));
  if (categoryOf(s)) add("Rename category", () => editCategory(categoryOf(s)));
  if (!example) {
    if (s.url) add("Open original web UI", () => openWeb(s.url));
    else if (s.canLaunch) add("Resume in original tool", async () => { await api("terminal", { id: s.id }); notice("Sent to Terminal"); });
    add("Copy resume command", () => copyCommand(s));
  }
  const archived = s.stage === "archive";
  add(archived ? "Restore session" : "Archive session", async () => {
    await updateSession(s, { stage: archived ? "inbox" : "archive" });
    notice(archived ? "Session restored" : "Session archived");
  });
  details.append(trigger, list);
  return details;
}

async function updateSession(s, changes) {
  if (example) { Object.assign(s, changes); render(); }
  else { await api("card", { id: s.id, changes }); await reload(); }
}

function openWeb(url) {
  if (!webTab || webTab.closed) {
    webTab = window.open("about:blank", "_blank");
    if (!webTab) throw Error("Allow Switchyard to open a session tab.");
    webTab.opener = null;
  }
  webTab.location.href = url;
  webTab.focus();
}

async function copyCommand(s) {
  const { command } = await api("command", { id: s.id });
  try { await navigator.clipboard.writeText(command); notice("Resume command copied"); }
  catch {
    const body = openDialog("Resume command");
    const text = el("textarea", "command"); text.readOnly = true; text.value = command;
    body.append(field("Run in the original project terminal", text));
    text.focus(); text.select();
  }
}

const drafts = new Map();

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    notice("Copied");
  } catch {
    const selection = window.getSelection();
    const target = document.activeElement?.closest(".message");
    const content = document.activeElement?.closest(".code-block")?.querySelector("pre") || target?.querySelector(".message-content");
    if (selection && content) {
      const range = document.createRange();
      range.selectNodeContents(content);
      selection.removeAllRanges();
      selection.addRange(range);
      notice("Text selected — press your copy shortcut");
    } else notice("Clipboard unavailable. Select the text to copy.");
  }
}

function messageText(text, formatted) {
  const block = el("div", "message-text");
  if (!formatted) { block.textContent = text; return block; }
  function inline(node, value) {
    const marks = /\x60([^\x60\n]+)\x60|\*\*([^*\n]+)\*\*/g;
    let offset = 0;
    for (const match of value.matchAll(marks)) {
      node.append(document.createTextNode(value.slice(offset, match.index)));
      node.append(el(match[1] ? "code" : "strong", "", match[1] || match[2]));
      offset = match.index + match[0].length;
    }
    node.append(document.createTextNode(value.slice(offset)));
  }
  for (const line of text.split("\n")) {
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    const list = /^\s*[-*]\s+(.+)$/.exec(line);
    if (heading) {
      const node = el("div", "chat-heading"); inline(node, heading[2]); block.append(node);
    } else if (list) {
      const node = el("div", "chat-list-item"); inline(node, list[1]); block.append(node);
    } else {
      const node = el("div", "chat-line"); inline(node, line || "\u00a0"); block.append(node);
    }
  }
  return block;
}

function messageBody(text, formatted) {
  const content = el("div", "message-content");
  // Render fenced code separately. Text nodes keep model output inert.
  const pattern = /^```([^\n]*)\n([\s\S]*?)^```[^\n]*(?:\n|$)/gm;
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > offset) content.append(messageText(text.slice(offset, match.index), formatted));
    const code = el("div", "code-block");
    const header = el("div", "code-header");
    header.append(el("span", "", match[1].trim() || "Code"), button("Copy code", "message-action", () => copyText(match[2])));
    const pre = el("pre"); pre.append(el("code", "", match[2]));
    code.append(header, pre); content.append(code);
    offset = match.index + match[0].length;
  }
  if (offset < text.length) content.append(messageText(text.slice(offset), formatted));
  return content;
}

function requestCard(request, answer) {
  const card = el("section", "request-card");
  card.append(el("h3", "", request.title || "Needs your response"));
  if (request.kind === "permission") {
    for (const resource of request.resources || []) card.append(el("pre", "request-detail", String(resource)));
    const actions = el("div", "form-actions");
    const buttons = ["Reject", "Allow once"].map((label, index) => button(label, index ? "primary" : "secondary",
      () => answer({ decision: index ? "once" : "reject" }, buttons)));
    actions.append(...buttons); card.append(actions);
  } else {
    const form = el("form", "request-form");
    const fields = [];
    if (request.kind === "form") {
      for (const fieldInfo of request.fields || []) {
        const label = fieldInfo.title || fieldInfo.key;
        if (fieldInfo.type === "external") {
          card.append(el("p", "hint", "Complete " + label + " in the original harness."));
          return card;
        }
        const wrap = el("div", "request-field");
        wrap.append(el("span", "field-label", label));
        if (fieldInfo.description) wrap.append(el("p", "hint", fieldInfo.description));
        let input, read;
        if (fieldInfo.type === "multiselect") {
          const boxes = (fieldInfo.options || []).map(item => {
            const box = el("input"); box.type = "checkbox"; box.value = item.value;
            box.checked = (fieldInfo.default || []).includes(item.value);
            const optionLabel = el("label", "choice"); optionLabel.append(box, document.createTextNode(item.label));
            wrap.append(optionLabel); return box;
          });
          read = () => boxes.filter(box => box.checked).map(box => box.value);
        } else {
          if (fieldInfo.type === "boolean" || (fieldInfo.options?.length && !fieldInfo.custom)) {
            input = el("select");
            input.append(option("", "Choose…"));
            if (fieldInfo.type === "boolean") input.append(option("true", "Yes"), option("false", "No"));
            else for (const item of fieldInfo.options) input.append(option(item.value, item.label));
          } else {
            input = el("input");
            if (["integer", "number"].includes(fieldInfo.type)) {
              input.type = "number"; input.step = fieldInfo.type === "integer" ? "1" : "any";
              if (fieldInfo.minimum !== undefined) input.min = fieldInfo.minimum;
              if (fieldInfo.maximum !== undefined) input.max = fieldInfo.maximum;
            }
            input.placeholder = fieldInfo.placeholder || "";
          }
          input.required = Boolean(fieldInfo.required);
          input.value = fieldInfo.default ?? "";
          input.setAttribute("aria-label", label);
          wrap.append(input);
          read = () => input.value === "" ? undefined : fieldInfo.type === "boolean" ? input.value === "true" :
            ["integer", "number"].includes(fieldInfo.type) ? Number(input.value) : input.value;
        }
        form.append(wrap); fields.push({ info: fieldInfo, wrap, input, read });
      }
    } else {
      for (const question of request.questions || []) {
        const wrap = el("div", "request-field");
        wrap.append(el("span", "field-label", question.question || question.header || "Question"));
        const choices = [];
        for (const item of question.options || []) {
          const choice = el("input");
          choice.type = question.multiple ? "checkbox" : "radio";
          choice.name = "q-" + fields.length;
          choice.value = item.label;
          const label = el("label", "choice");
          label.append(choice, document.createTextNode(item.label + (item.description ? " — " + item.description : "")));
          wrap.append(label); choices.push(choice);
        }
        const custom = el("input"); custom.placeholder = "Your answer";
        custom.setAttribute("aria-label", "Custom answer");
        if (question.custom !== false || !choices.length) wrap.append(custom);
        form.append(wrap); fields.push({ wrap, read: () => custom.value.trim() ? [custom.value.trim()] :
          choices.filter(choice => choice.checked).map(choice => choice.value) });
      }
    }
    function formValues() {
      const answer = Object.create(null);
      for (const f of fields) {
        const when = f.info?.when || [];
        const visible = when.every(c => {
          const previous = answer[c.key];
          if (previous === undefined) return false;
          const equal = Array.isArray(previous) ? previous.includes(c.value) : previous === c.value;
          return c.op === "eq" ? equal : !equal;
        });
        f.wrap.hidden = !visible;
        if (f.input) f.input.disabled = !visible;
        if (visible && f.info && f.read() !== undefined) answer[f.info.key] = f.read();
      }
      return answer;
    }
    form.addEventListener("input", formValues); formValues();
    const send = el("button", "primary", "Send answer"); send.type = "submit";
    form.append(send);
    form.onsubmit = event => {
      event.preventDefault();
      if (request.kind === "form") answer({ answer: formValues() }, [send]);
      else answer({ answers: fields.map(f => f.read()) }, [send]);
    };
    card.append(form);
  }
  return card;
}

function openConversation(session) {
  const body = openDialog(session.title);
  dialog.classList.add("conversation");
  const meta = el("div", "conversation-meta", [harnessNames[session.harness], session.directory?.split("/").filter(Boolean).pop()].filter(Boolean).join(" · "));
  const transcript = el("div", "transcript");
  transcript.setAttribute("aria-label", "Conversation");
  transcript.tabIndex = 0;
  transcript.append(el("p", "conversation-empty", "Loading conversation…"));
  const requests = el("div", "requests");
  const form = el("form", "composer");
  const input = el("textarea");
  input.placeholder = "Reply to this session…"; input.rows = 3; input.maxLength = 100000;
  input.setAttribute("aria-label", "Reply");
  input.value = drafts.get(session.id) || "";
  input.oninput = () => drafts.set(session.id, input.value);
  const status = el("span", "chat-status", "Connecting…"); status.setAttribute("role", "status");
  const send = el("button", "primary", "Send"); send.type = "submit"; send.disabled = true;
  const actions = el("div", "composer-actions");
  actions.append(status, send); form.append(input, actions);
  body.append(meta, transcript, requests, form);
  const controller = new AbortController();
  const signal = controller.signal;
  let timer, messagesKey, pendingKey, sending = false, ready = false, first = true;
  let sample = [{id: "sample-user", role: "user", text: session.title},
                {id: "sample-agent", role: "assistant", text: session.note || "Ready when you are."}];
  dialog.addEventListener("close", () => { controller.abort(); clearTimeout(timer); }, { once: true });

  function renderMessages(messages, available) {
    const key = JSON.stringify([messages, available]);
    if (key === messagesKey) return;
    messagesKey = key;
    const atBottom = first || transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 80;
    const fragment = document.createDocumentFragment();
    for (const message of messages) {
      const user = message.role === "user";
      const row = el("article", "message " + (user ? "user-message" : "agent-message"));
      const header = el("div", "message-head");
      const menu = el("div", "message-menu");
      menu.append(button("Copy", "message-action", () => copyText(message.text)));
      if (user) menu.append(button("Edit & resend", "message-action", () => {
        input.value = message.text; drafts.set(session.id, input.value); input.focus();
      }));
      header.append(el("strong", "", user ? "You" : harnessNames[session.harness]), menu);
      row.append(header, messageBody(message.text, !user)); fragment.append(row);
    }
    if (!messages.length) fragment.append(el("p", "conversation-empty", available ? "No messages yet." : "Conversation history is unavailable on this device."));
    transcript.replaceChildren(fragment);
    if (atBottom) transcript.scrollTop = transcript.scrollHeight;
    first = false;
  }

  async function refresh() {
    if (signal.aborted) return;
    try {
      const result = example ? {messages:sample, available:true, canSend:true, running:false, pending:[]} :
        await api("chat/read", {id:session.id}, signal);
      if (signal.aborted) return;
      renderMessages(result.messages, result.available);
      ready = result.canSend;
      send.disabled = !ready || sending || result.running || result.pending.length > 0;
      input.disabled = !result.available && !ready;
      status.textContent = result.error || (result.pending.length ? "Needs your response" :
        result.running ? harnessNames[session.harness] + " is working…" : ready ? "⌘ / Ctrl + Enter to send" : "Open the original harness to reply");
      const nextPending = JSON.stringify(result.pending);
      if (nextPending !== pendingKey) {
        pendingKey = nextPending;
        requests.replaceChildren(...result.pending.map(request => requestCard(request, async (data, buttons) => {
          buttons.forEach(b => b.disabled = true);
          try {
            await api("chat/respond", {id:session.id, request:request.id, ...data});
            clearTimeout(timer); await refresh();
          } catch (err) { status.textContent = err.message; buttons.forEach(b => b.disabled = false); }
        })));
      }
    } catch (err) {
      if (!signal.aborted) status.textContent = err.message;
    } finally {
      if (!signal.aborted) { clearTimeout(timer); timer = setTimeout(refresh, 1800); }
    }
  }

  input.onkeydown = event => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault(); form.requestSubmit();
    }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || send.disabled || sending) return;
    sending = true; send.disabled = true; status.textContent = "Sending…";
    try {
      if (example) sample = [...sample, {role:"user", text, id:String(sample.length)},
        {role:"assistant", text:"Example response", id:String(sample.length + 1)}];
      else await api("chat/send", {id:session.id, text});
      if (drafts.get(session.id)?.trim() === text) drafts.delete(session.id);
      if (input.value.trim() === text) input.value = "";
      status.textContent = "Sent";
    } catch (err) {
      status.textContent = err.message;
      sending = false; send.disabled = false; return;
    }
    sending = false;
    clearTimeout(timer); await refresh();
  };
  refresh();
}

function openDialog(title) {
  dialog.classList.remove("conversation");
  const body = $("dialog-body");
  const heading = el("div", "dialog-head");
  const name = el("h2", "", title); name.id = "dialog-title";
  const close = button("×", "close", () => dialog.close()); close.setAttribute("aria-label", "Close");
  heading.append(name, close); body.replaceChildren(heading);
  if (!dialog.open) {
    opener = { element: document.activeElement, key: focusKey(document.activeElement) };
    dialog.showModal();
  }
  return body;
}

function finishForm(form, label, save) {
  const error = el("p", "error"); error.setAttribute("role", "alert"); error.hidden = true;
  const actions = el("div", "form-actions");
  const submit = el("button", "primary", label); submit.type = "submit";
  actions.append(button("Cancel", "quiet", () => dialog.close()), submit); form.append(error, actions);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true; error.hidden = true;
    try { await save(); if (form.isConnected) dialog.close(); }
    catch (err) { error.textContent = err.message; error.hidden = false; }
    finally { submit.disabled = false; }
  };
}

function editCategory(existing, session) {
  const body = openDialog(existing ? "Rename category" : "New category");
  const form = el("form"), name = el("input");
  name.required = true; name.maxLength = 48; name.value = existing?.name || "";
  form.append(field("Category name", name)); body.append(form);
  finishForm(form, existing ? "Save" : "Create and assign", async () => {
    const value = name.value.trim();
    if (!value) throw Error("Enter a category name.");
    const color = existing?.color || ["teal", "violet", "amber", "blue", "berry", "moss"][desk.collections.length % 6];
    if (example) {
      if (desk.collections.some(c => c !== existing && c.name.toLowerCase() === value.toLowerCase())) throw Error("That name is already in use.");
      if (existing) existing.name = value;
      else {
        const category = { id: crypto.randomUUID(), name: value, color };
        desk.collections.push(category); session.collection = category.id;
      }
      render();
    } else {
      await api("collection", { id: existing?.id, session: session?.id, name: value, color });
      await reload();
    }
  });
  name.focus();
}

function editNote(s) {
  const body = openDialog("Session note");
  const form = el("form"), note = el("textarea");
  note.rows = 4; note.maxLength = 4000; note.value = s.note; note.placeholder = "Where did you leave off?";
  form.append(field(s.title, note)); body.append(form);
  finishForm(form, "Save note", () => updateSession(s, { note: note.value.trim() }));
  note.focus();
}

function addSessions(method = "id") {
  const body = openDialog("Add sessions");
  const source = el("select");
  source.append(option("id", "Session ID"), option("link", "OpenCode session link"), option("database", "OpenCode database"), option("import", "JSON session list"));
  source.value = method;
  source.onchange = () => { addSessions(source.value); $("dialog-body").querySelector("select").focus(); };
  const form = el("form");
  body.append(field("Add from", source), form);
  if (method === "id") {
    const harness = el("select"), id = el("input"), title = el("input"), folder = el("input");
    for (const [key, label] of Object.entries(harnessNames)) harness.append(option(key, label));
    id.required = true; id.spellcheck = false;
    harness.onchange = () => { id.placeholder = harness.value === "opencode" ? "ses_…" : "Session UUID"; };
    harness.onchange();
    title.required = true; title.maxLength = 4096;
    folder.placeholder = "/path/to/project"; folder.spellcheck = false;
    form.append(el("p", "hint", "Sessions on this device appear automatically. You can also save a session by ID."),
      field("Harness", harness), field("Session ID", id), field("Session title", title), field("Project directory (optional)", folder));
    finishForm(form, "Add session", async () => {
      const directory = folder.value.trim();
      if (directory && !directory.startsWith("/")) throw Error("Enter an absolute project directory.");
      await api("import", { sessions: [{ harness: harness.value, id: id.value.trim(), title: title.value, directory }] });
      resetFilters(); await reload();
    });
  } else if (method === "link") {
    const url = el("input"); url.type = "url"; url.required = true; url.spellcheck = false; url.placeholder = "http://localhost:4096/…/session/ses_…";
    const title = el("input"); title.required = true; title.maxLength = 4096; title.placeholder = "What is this session about?";
    form.append(field("Local OpenCode session URL", url), field("Session title", title));
    finishForm(form, "Add session", async () => {
      await api("link", { url: url.value, title: title.value }); resetFilters(); await reload();
    });
  } else if (method === "database") {
    const path = el("input"); path.required = true; path.spellcheck = false; path.value = desk.source.path || "";
    form.append(field("Database path", path), el("p", "hint", "Reads session metadata on this machine and refreshes the list every 30 seconds."));
    finishForm(form, "Connect", async () => {
      await api("source", { path: path.value }); resetFilters(); await reload();
    });
  } else {
    const file = el("input"); file.type = "file"; file.accept = ".json,application/json";
    const paste = el("textarea"); paste.rows = 3; paste.spellcheck = false;
    const alternative = el("details"); alternative.append(el("summary", "link", "Paste JSON instead"), field("Session list JSON", paste));
    form.append(el("pre", "command", "opencode session list --format json > sessions.json"), field("Session list file", file), alternative);
    file.onchange = () => { if (file.files[0]) paste.value = ""; };
    paste.oninput = () => { file.value = ""; };
    finishForm(form, "Import sessions", async () => {
      const f = file.files[0];
      if (f && f.size > 10 * 1024 * 1024) throw Error("Choose a file smaller than 10 MB.");
      const raw = f ? await f.text() : paste.value;
      let rows;
      try { rows = JSON.parse(raw); } catch { throw Error("Choose a JSON file or paste a valid session list."); }
      if (!Array.isArray(rows)) throw Error("Expected a JSON array of session records.");
      const sessions = rows.map(r => ({ id: r?.id, harness: r?.harness, title: r?.title, directory: r?.directory, updated: r?.updated }));
      await api("import", { sessions }); resetFilters(); await reload();
    });
  }
}

function transferNotes() {
  const body = openDialog("Transfer notes");
  body.append(el("p", "hint", "Move notes and categories between laptops in a private, unencrypted JSON file. They attach to matching session IDs, even if you add the sessions later."));
  const form = el("form"), file = el("input"), replace = el("input");
  const download = button("Export notes and categories", "secondary", async () => {
    download.disabled = true; exportError.hidden = true;
    try {
      const backup = await api("notes");
      const blob = new Blob([JSON.stringify(backup)], { type: "application/json" });
      if (blob.size > 64 * 1024 * 1024) throw Error("This transfer exceeds the 64 MB file limit.");
      const url = URL.createObjectURL(blob), link = el("a");
      link.href = url; link.download = "switchyard-notes.json";
      body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) { exportError.textContent = err.message; exportError.hidden = false; }
    finally { download.disabled = false; }
  });
  const exportError = el("p", "error"); exportError.setAttribute("role", "alert"); exportError.hidden = true;
  file.type = "file"; file.accept = ".json,application/json"; file.required = true;
  replace.type = "checkbox";
  const label = el("label", "transfer-check");
  label.append(replace, document.createTextNode("Use incoming notes and categories when both laptops have a value"));
  form.append(field("Import a notes file", file), label);
  body.append(download, exportError, form);
  finishForm(form, "Import notes", async () => {
    const f = file.files[0];
    if (!f || f.size > 64 * 1024 * 1024) throw Error("Choose a Switchyard notes file under 64 MB.");
    let backup;
    try { backup = JSON.parse(await f.text()); } catch { throw Error("This file is not valid JSON."); }
    const result = await api(replace.checked ? "notes/replace" : "notes/merge", backup);
    await reload(); notice("Processed annotations for " + result.sessions + " session" + (result.sessions === 1 ? "" : "s"));
  });
}

function startExample() {
  example = true; ++requestVersion; resetFilters();
  desk = {
    source: {}, terminal: false,
    collections: [{id: "dev", name: "Development", color: "teal"}, {id: "research", name: "Research", color: "violet"}],
    sessions: [
      {id: "example1", harness: "claude", title: "Fix duplicate search results", directory: "/example/atlas", collection: "dev",
        note: "Checking the pagination fix against the saved query.", updated: Date.now() - 180000},
      {id: "example2", harness: "codex", title: "Compare offline storage options", directory: "/example/field-notes", collection: "research",
        note: "SQLite handles the expected volume. Next step is to test on mobile.", updated: Date.now() - 3600000},
      {id: "ses_example3", harness: "opencode", title: "Review the settings screen", directory: "/example/lantern", collection: null,
        needsReply: true, note: "Waiting for a choice between two layouts.", updated: Date.now() - 7200000}
    ]
  };
  render();
}

$("leave").onclick = async () => {
  try { const actual = await api("desk"); example = false; desk = actual; ++requestVersion; resetFilters(); render(); }
  catch (err) { problem(err.message); }
};
$("add").onclick = () => addSessions();
$("transfer").onclick = transferNotes;
$("search").oninput = render;
$("filter").onchange = () => { filter = $("filter").value; render(); };
dialog.addEventListener("close", () => {
  if (opener?.element.isConnected) opener.element.focus();
  else if (opener?.key) restore(opener.key);
  else $("main").focus();
});
document.addEventListener("click", event => {
  for (const menu of document.querySelectorAll(".more[open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
document.addEventListener("keydown", event => {
  if (dialog.open) return;
  if (event.key === "Escape") {
    const menu = document.querySelector(".more[open]");
    if (menu) { menu.open = false; menu.querySelector("summary").focus(); }
  }
  if (event.key === "/" && !$("toolbar").hidden && !event.metaKey && !event.ctrlKey && !event.altKey &&
      !["INPUT", "SELECT", "TEXTAREA"].includes(event.target.tagName)) {
    event.preventDefault(); $("search").focus();
  }
});

function canRefresh() {
  return !example && !dialog.open && !document.hidden && !document.querySelector("#results details[open]") &&
    !(window.CSS?.supports("selector(select:open)") && document.querySelector("select:open"));
}
function autoRefresh() { if (canRefresh()) reload().catch(err => problem(err.message)); }
setInterval(autoRefresh, 30000);
setInterval(refreshRequests, 5000);
document.addEventListener("visibilitychange", autoRefresh);
document.addEventListener("visibilitychange", refreshRequests);
reload().catch(err => { problem(err.message); $("results").setAttribute("aria-busy", "false"); });
refreshRequests();
