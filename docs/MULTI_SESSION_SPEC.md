All anchors verified. The investigators' map is accurate. Now I have everything needed to write the spec.

# DESIGN SPEC — MIVIS Multi-Session Conversations

Status: design only, no implementation. Anchors are `file:line` from the current `BlueArchive` branch (verified against source). Flagged user decisions are marked **DECISION NEEDED**.

---

## 0. Goal & non-goals

**Goal.** Turn MIVIS from one global conversation into N simultaneous, independent conversations. Each chat tab is a distinct conversation with its **own** message history, its **own** LLM context, and — the core ask — its **own belief**. Belief extracted in conversation A must never be injected into conversation B. Add a conversation archive to reopen closed conversations, and replace the per-window LOG button with a per-tab BDI button.

**Already decided by user.** Simultaneous multi-tabs + conversation archive; fresh start (ignore existing ~30 messages, no migration); design-spec first.

**Non-goals.** No migration of existing data. No cross-conversation "user profile" layer (could be a future global belief tier; out of scope). No change to the second UI (`visualize_screen`), to `location_history`, or to character/persona selection.

---

## 1. CORE MODEL — what a "conversation" is

A **conversation** (= session) is the unit a chat tab represents.

```
Conversation {
  id:         str   # uuid4 hex, the routing key everywhere
  title:      str   # short label; auto from first user msg, user-renamable
  created_at: datetime
  updated_at: datetime   # bumped on each message; archive sort key
  archived:   bool       # closed-but-kept vs active (default 0)
}
```

### Scoped to a conversation (per-`conversation_id`)
| Concern | Today (global) | Source anchor |
|---|---|---|
| Messages (user/ai events) | one flat `conversation_events` pool | `conversation_state_tracker.py:42-49` |
| Belief blob | single `'beliefs'` key | tracker `:337/:350`; app `:1350/:1398` |
| LLM history slice | `self.conversation_history` (one list) | `llm_client.py:22` |
| Belief inject (per-turn suffix) | built from global belief | `app.py:1217/1224` |
| Turn trace / open turn | `_last_turn_trace`, `_turn_trace` | `app.py:1310/1338/1341` |
| BDI decision / `get_bdi_state` | `_last_bdi_decision`, global belief+prompt | `app.py:1258/1432/1451` |
| Current user message field | `self._current_user_message` (single) | `app.py:1161` |
| Restore on open | one stream `get_recent_messages(30)` | `app.py:1813/1822` |
| Silence/turn-rhythm gating | global last-utterance + turn count | engine `:299/:311` |
| Greeting-once / session start | global `session_start_time` + recent activity | trigger `:193-199`; tracker `:297` |

### Stays GLOBAL (one human, one device, one persona)
| Concern | Why global | Anchor |
|---|---|---|
| Persona / character / `few_shot` | one persona shared across tabs | `llm_client.py:26`; `app.py:1084` |
| `system_prompt` / tools registry | identical capability for every tab | `llm_client.py:27,30-31`; `app.py:1090-1094` |
| `is_user_active` | "is the human present" — about the person, not the chat | tracker `:265` |
| `track_user_activity` (presence pings) | device-level GUI/voice signals | tracker `:119` |
| In-memory proactive cooldown | one physical TTS/voice output channel | engine `:332-345` |
| `location_history` | one physical device location | `location_service.py:78-86` |
| `user_mode` | one user persona/mode for the device | `user_mode.py:48-53` |

### Proactive engine: global vs per-session (RECOMMENDED, **DECISION NEEDED**)
The proactive subsystem is split — this is subtle and a flagged decision.

- **Keep GLOBAL: presence + cooldown.** `is_user_active` (tracker `:265`) and `track_user_activity` (tracker `:119`) answer "is the human at the keyboard." There is one human regardless of N tabs — querying across all of `conversation_events` (no `conversation_id` filter) is the *correct* semantic. The proactive in-memory cooldown (`utterance_decision_engine.py:332-345`) rate-limits the single physical speaker — keep global.

- **Make PER-SESSION: rhythm + greeting.** Silence/turn gating (`engine:299/311`) and greeting-once (`trigger:193-199`, `session_start_time` tracker `:297`) are about a *specific* conversation's rhythm. If left global, a busy conversation A suppresses proactive speech into idle conversation B, and the greeting fires in only one of N tabs.

- **The hard question (DECISION NEEDED): which conversation does a proactive utterance target?** A spontaneous greeting/nudge has no inbound message, so it has no obvious `conversation_id`. Recommended default: **proactive utterances target the active/focused conversation** (the foreground tab), tracked as `SessionManager.active_id`. This keeps one speaker, one target, and reuses the global cooldown. Simplest correct behavior; revisit only if the user wants per-tab autonomous nudges.

---

## 2. DATA SCHEMA — exact SQLite changes

Shared file `jarvis_state.db` stays shared. `location_service.py` (`location_history`) and `user_mode.py` (`user_mode` key) are **untouched** — confirmed they own disjoint tables/keys.

### 2.1 New table `conversations`
```sql
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,        -- uuid4 hex
    title       TEXT,
    created_at  DATETIME NOT NULL,
    updated_at  DATETIME NOT NULL,
    archived    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_conv_updated ON conversations(archived, updated_at);
```
Created in `_initialize_database` (`conversation_state_tracker.py:38-49`).

### 2.2 Add `conversation_id` to `conversation_events`
```sql
-- conversation_state_tracker.py:42-49
CREATE TABLE IF NOT EXISTS conversation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,          -- NEW; NULL only for legacy/global presence rows
    event_type TEXT NOT NULL,
    content TEXT,
    timestamp DATETIME NOT NULL,
    metadata TEXT
);
```
**Note on `track_user_activity` (presence) rows.** Because `is_user_active` must scan across *all* presence rows regardless of conversation, presence pings are written with `conversation_id = NULL` (global). So the column is **nullable**, not `NOT NULL`. Conversational events (`user_message`/`ai_message`) always carry a real id.

Convert indexes to composite (`:62`, `:67`):
```sql
CREATE INDEX IF NOT EXISTS idx_events_conv_ts   ON conversation_events(conversation_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_events_conv_type ON conversation_events(conversation_id, event_type);
```
Keep a plain `idx_events_timestamp` for the un-scoped `is_user_active`/presence scan.

### 2.3 Belief storage — **RECOMMENDED: namespaced key** (not a new table)
`session_state` (`:52-58`) is shared with `user_mode.py`. Changing its PK to `(conversation_id, key)` would force edits in `user_mode.py:69/84/101`. The **safe, minimal** change keeps the table shape and only namespaces the tracker's own keys:

- `beliefs` → `beliefs:{conversation_id}`
- `session_start_time` → `session_start_time:{conversation_id}`
- `user_mode` → **unchanged** (global singleton; `user_mode.py` untouched)

(Alternative: a dedicated `beliefs(conversation_id PK, value, updated_at)` table — cleaner conceptually but more code and a second storage path. Namespaced key is recommended for this scope.)

### 2.4 New / changed tracker method signatures
All conversational reads/writes gain a leading `conversation_id`. Presence/global ones do not.

**Add `conversation_id`:**
```
track_user_message(conversation_id, message, timestamp=None)     # :77
track_ai_message(conversation_id, message, timestamp=None)       # :98
get_recent_messages(conversation_id, limit=30)                   # :164  (restore path)
get_recent_activity(conversation_id, minutes=10)                 # :139  (greeting check)
clear_conversation_events(conversation_id)                       # :191
clear_beliefs(conversation_id)                                   # :199
get_conversation_turn_count(conversation_id, minutes=10)         # :207
get_last_user_utterance_time(conversation_id)                    # :225
get_last_ai_utterance_time(conversation_id)                      # :245
get_session_start_time(conversation_id)                          # :297
set_session_start_time(conversation_id, timestamp=None)          # :315
get_beliefs(conversation_id)                                     # :337
set_beliefs(conversation_id, beliefs)                            # :350
```
**Stay global (no `conversation_id`):** `is_user_active` (`:265`), `track_user_activity` (`:119`).

**New conversation-CRUD methods (for archive + SessionManager):**
```
create_conversation(title=None) -> conversation_id          # INSERT into conversations; default title
list_conversations(include_archived=False) -> [ {id,title,created_at,updated_at,archived}, ... ]
rename_conversation(conversation_id, title)
set_archived(conversation_id, archived: bool)               # close (keep) vs reopen
delete_conversation(conversation_id)                         # DELETE conversation + its events + belief keys
touch_conversation(conversation_id)                          # bump updated_at (called on each message)
```

### 2.5 Callers to thread `conversation_id` through
`app.py`: `track_user_message` `:1113/:1561`; `track_ai_message` `:1239`; `get_beliefs` `:1218/:1350/:1379/:1434`; `set_beliefs` `:1398`; `get_recent_messages` `:1822`; `clear_conversation_events` `:1613`. The connection is process-global (`:1769`, `check_same_thread=False`), so the id is threaded through **call sites**, not the constructor. Proactive: `engine:299/311/371`, `trigger:193/194`.

---

## 3. RUNTIME / SESSION MANAGER

### 3.1 SessionManager (new, small)
A thin coordinator owned by `MivisApp` (alongside `self.llm_client` at `app.py:143`, `self.state_tracker` at `:1769`).

```
SessionManager {
  active_id: str
  sessions: Dict[conversation_id, SessionState]
}
SessionState {
  history:      list          # this conversation's LLM messages
  belief_cache: str|dict|None # last belief blob (DB-backed; cache optional)
  last_turn_trace, turn_trace, last_bdi_decision, current_user_message
}
```
`active_id` is the foreground tab (drives proactive targeting, §1). `sessions[cid]` is created lazily on first message or on restore.

### 3.2 LLMClient: one client, swappable history — **RECOMMENDED** (DECISION NEEDED)
**Recommendation: ONE `LLMClient`, per-conversation history; NOT N instances.**

Rationale (verified): `system_prompt`, `few_shot`, `functions`/`function_definitions`, the SDK `self.client`, and all `_register_*` tool wiring (`app.py:1090-1094`) are persona/capability-shared and identical across tabs — N clients would duplicate all of that and re-register every tool N times. Only `self.conversation_history` (`llm_client.py:22`) is genuinely per-session, and `_remember` (`:80-85`) + the `[-10:]` trim (`:197/260/389/466`) + `_MAX_HISTORY_MESSAGES=40` (`:13`) already isolate it.

**Shape.** Either (a) `chat_stream(..., conversation_id)` reads/writes `histories[cid]` instead of `self.conversation_history`, or (b) the caller passes the history list in/out as an argument. Belief is already injected transiently as `system_suffix` (`app.py:1217/1224`), so belief does **not** need to live on the client — it is supplied per turn from the active conversation's belief.

**Concurrency caveat (must address).** `chat_stream` is not concurrency-safe if two tabs stream against swapped `self.` state simultaneously. Two acceptable mitigations:
- **Per-conversation history passed as an argument** (no shared mutable `self.conversation_history`) — cleanest, naturally reentrant.
- **A per-conversation lock** if we keep the swap-`self.`-before-call approach.

Passing history as an argument is preferred because it removes the shared-mutable-state hazard entirely.

### 3.3 Message routing — THE CRUX
Today the chat entry carries no session context: `_on_chat_message(text)` (`app.py:1549`) → global `track_user_message(text)` (`:1562`) → `_process_user_message(text)` → `_llm_chat_thread` (`:1132`), which sets the single `self._current_user_message` (`:1161`). Verified: there is no field telling the backend which tab a message belongs to. Every per-session change keys off the id this bridge introduces.

**Wiring (both UI paths):**
1. `chat.js:781` — `on_send_message(text)` → `on_send_message(text, conversationId)` where `conversationId` is read from the active chat pane (`#panes .pane.active` dataset). Optional 2nd arg keeps it back-compatible.
2. `webview_gui.py:79-82` — `on_send_message(self, text, conversation_id=None)` → `cb(text, conversation_id)`.
3. Electron WS path (`ws_gui.py:39/110/77`): args forward positionally through `_dispatch`, reusing the same `JsApi`, so the leading-arg change flows through unchanged once `JsApi.on_send_message` accepts it.
4. Callback `app.py:353` (`send_chat_message`) → `_on_chat_message(text, conversation_id)` → `_process_user_message(text, conversation_id)` → `_llm_chat_thread(message, conversation_id)`; `self._current_user_message` (`:1161`) becomes `sessions[cid].current_user_message`.

### 3.4 Belief, trace, BDI keyed by conversation_id
- **Belief.** `_format_belief_block(conversation_id)` (`app.py:1346`) reads `get_beliefs(cid)`; `_extract_and_persist_beliefs(..., conversation_id)` (`:1374`) reads/writes `get_beliefs(cid)`/`set_beliefs(cid, ...)`. The per-turn suffix (`:1217/1224`) is built from the turn's `cid`. **This is the isolation mechanism (§6).**
- **Trace.** `_last_turn_trace`/`_turn_trace` (`:1310/1338/1341`) → `sessions[cid]`; `_trace_into`/`_trace_end` operate on the turn's session.
- **BDI.** `_last_bdi_decision` (`:1258`) → `sessions[cid]`; `get_bdi_state(conversation_id)` (`:1432`) reads `get_beliefs(cid)` (`:1434`) and rebuilds the effective prompt from `_format_belief_block(cid)` (`:1445`). `_push_bdi_update(conversation_id, ...)` (`:1424`). The JS BDI tab passes the active conversation's id.
- **Restore.** `_restore_previous_conversation` (`:1813`, called once at `:423`) becomes `restore(conversation_id)` run **on tab open**, fetching `get_recent_messages(cid, 30)` (`:1822`) and seeding `sessions[cid].history` (not the shared client). `user_mode_manager` (`:1437/1773`) stays global.

---

## 4. UI / TABS

### 4.1 Pane-per-tab — **RECOMMENDED** (DECISION NEEDED)
**Recommendation: each chat session = its own pane `#pane-chat-<id>` with its own chat-area.** Not "one chat-area, swap content."

Why: render is single-area-hardwired. `MivisBubble` appends to `getElementById('chat-area')` (`chat.js:491`); same literal lookup in `addUserMessage` (`:574`), `addUserMessageInstant` (`:583`), `addHistoryDivider` (`:625`), `clearConversation` (`:738`), and scroll (`scrollToBottom` `:325`). Streaming/active state is module-global: `state.streamingId/streamingBuffer/streamingBubble` (`:12-22`), `vn.active` (`:341`). Swapping content in one area would force serializing/restoring all of that on every tab switch — fragile. Separate panes let each transcript and each in-flight stream coexist with no save/restore dance. `activatePane` keys purely on element id + `data-pane` (`fs_browser.js:183-199`), so N chat panes coexist cleanly — confirmed.

**Render refactor (moderate, contained to `chat.js`):**
1. Add a resolver `activeChatArea()` returning `#panes .pane.active .chat-area` (fallback to the static `#chat-area`), and replace the ~6 literal `getElementById('chat-area')` lookups.
2. Make chat-area class-based (`.chat-area`) per pane, or stamp `#chat-area-<id>`.
3. Move per-session streaming/active state (`state.streaming*`, `vn.active`, typewriter timers) into a per-pane record keyed by `conversation_id` — the `terminal_tab.js` closure pattern is the model.
4. KaTeX/map/markdown (`formatMessage`, `initMapsInElement`) already operate on a passed element — no change.

**Reverse bridge (Python→JS render).** `add_user_message`/`add_mivis_message` (`webview_gui.py:709-717`) and streaming (`:747-768`, `_streaming_id` at `:749`) are session-blind. Add an optional `conversation_id` that is emitted to JS (`addMivisMessage(text, ts, convId)`), and have the JS resolver route to `#pane-chat-<convId>`'s area. Streaming id becomes per-conversation. Optional arg defaulting to the active session keeps it back-compatible.

### 4.2 Chat-session factory + new-conversation button
- New factory `openChatTab(convId, title)` modeled on `openTerminalTab` (`terminal_tab.js:25-156`): builds `#pane-chat-<id>` (with its own `.chat-area` + input row) and a `<button class="shell-tab" data-pane="pane-chat-<id>">` with a `×` close span, appends to `#shell-tabs`, calls `activatePane(pid)`.
- **새 대화 button.** None exists today. Add a `+` affordance on `#shell-tabs` (`index.html:121`) or a button in `#toolbar-main` (next to `#btn-reset` `:102`). Handler: backend `create_conversation()` → `openChatTab(newId)`. (Repurposing reset, §5.)
- **MAIN CHAT** static tab (`index.html:121-125`, no `×`) becomes the host for the default session created at launch (§7); it can keep its non-closable status or gain a `×` — minor.

### 4.3 Per-tab BDI button replaces LOG
- LOG today: `#vn-log-toggle` (`index.html:137`) → `toggleConversationLog()` (`chat.js:670-682`) showing `#vn-log-panel` (`:138-144`), fed by `appendLog` (`chat.js:441-458`). It is per-window global (one `#vn-log-body`).
- Replace with a per-tab BDI button calling `openBdiTab(convId)` — `handleBdi()` (`chat.js:813-820`) already wraps `window.openBdiTab()` (`bdi_tab.js:366`). Once BDI state is per-session (§3.4), the button passes its tab's `conversation_id`. Remove LOG button/panel/`appendLog`, or fold the transcript into the archive view.

### 4.4 Conversation archive = APPS tile
- One tile (pattern confirmed reusable, `apps.js:13-22/57-66`):
  `{ id:'archive', label:'Conversations', icon:'🗂', type:'action', action:'openArchiveTab' }`
- `archive_tab.js` mirrors `settings_tab.js` `ensureTab`/`activate` (`settings_tab.js:69-105`) to open `#pane-archive`, listing conversations from `list_conversations(include_archived=True)` with **open / rename / delete** actions. `activatePane('pane-archive')` works unchanged.
- Opening an archived conversation: `set_archived(cid, False)` + `openChatTab(cid, title)` (restore runs on open, §3.4). If already open, just `activatePane`.

---

## 5. RESET / NEW-CONVERSATION + CONFIRM

- **"새 대화" is now NON-destructive.** Today reset (`#btn-reset` `:102` → `handleReset` `chat.js:809` → `on_reset` `webview_gui.py:89` → `reset_conversation` → `_reset_conversation` `app.py:1602`) wipes the one transcript, the one client history, and DB events globally (`clear_conversation_events` `:1613`). In the multi-session model, "새 대화" instead **creates a new conversation + tab** and leaves all existing conversations intact.
- **Closing a tab ≠ delete.** Tab close calls `set_archived(cid, True)` (keep in archive), removes the pane/tab from the DOM, and drops `sessions[cid]` from memory. The conversation and its events/belief persist.
- **Delete is explicit + confirmed.** Only the archive's per-row Delete triggers `delete_conversation(cid)` (removes the `conversations` row, its `conversation_events` rows, and its `beliefs:{cid}`/`session_start_time:{cid}` keys). Gate behind a confirm dialog. The old global "blow away everything" reset semantics are retired; an optional per-tab "clear this conversation" can map to `clear_conversation_events(cid)` + `clear_beliefs(cid)` if desired, but is not the default action.

---

## 6. BELIEF ISOLATION — the core guarantee

This is the user's primary ask, restated precisely.

**Storage.** Belief is stored per conversation under key `beliefs:{conversation_id}` (§2.3). There is no shared `'beliefs'` key anymore. Conversation A's belief lives at `beliefs:A`, B's at `beliefs:B`. Neither read nor write of A's key can touch B's row — they are physically different rows in `session_state`.

**Injection.** Per turn, the suffix is built by `_format_belief_block(conversation_id)` (`app.py:1346/1217/1224`), which calls `get_beliefs(conversation_id)` (tracker `:337`). The turn's `conversation_id` comes from the routed message (§3.3): `chat.js` → `on_send_message(text, convId)` → `_on_chat_message(text, convId)` → `_llm_chat_thread(text, convId)` → `_format_belief_block(convId)`. So a turn in tab B can only ever fetch `beliefs:B`. **A's facts can never enter B's prompt** because B's code path never reads A's key.

**Extraction.** After a turn, `_extract_and_persist_beliefs(..., conversation_id)` (`app.py:1374/1379/1398`) reads `get_beliefs(cid)` and writes `set_beliefs(cid, ...)` — always the same conversation it ran in. Extraction from A writes only `beliefs:A`.

**Why this is airtight.** Isolation is structural, not behavioral: the only way belief could leak is a code path that reads a `conversation_id` other than the turn's. As long as every belief read/write takes the turn's `cid` and never a hardcoded/global key, leakage is impossible. The single remaining hazard is the concurrency one in §3.2 (two tabs streaming against swapped client state) — solved by passing per-conversation history as an argument rather than mutating shared `self.` fields. (`get_bdi_state(cid)` `:1432` likewise reads only `beliefs:cid`.)

---

## 7. MIGRATION / EDGE CASES

- **Fresh start, no migration.** Existing ~30 global events are ignored (user decision). Either leave them (rows with `conversation_id = NULL`, never surfaced) or one-time drop — both fine; no backfill.
- **First launch, no sessions.** On startup, if `list_conversations()` is empty, `SessionManager` auto-creates one default conversation (`create_conversation("새 대화")`) and binds it to the static MAIN CHAT tab (`index.html:121-125`); `active_id` = that id. So the app always boots into a usable conversation.
- **Empty archive.** Archive pane renders an empty-state message; no error path.
- **Bridge allowlist additions.** Add the new `JsApi` methods so both UI paths permit them: `on_send_message(text, conversation_id=None)` (changed), `create_conversation`, `list_conversations`, `rename_conversation`, `archive_conversation` (set_archived), `delete_conversation`, `restore_conversation(cid)`, `get_bdi_state(cid)`. For Electron, register the new inbound methods in `_WS_INBOUND` (`ws_gui.py:39`); the positional `_dispatch` (`ws_gui.py:110`) forwards them via the shared `JsApi` (`:77/30`) unchanged. Reverse render methods (`webview_gui.py:709-768`) gain the optional `conversation_id`.
- **Both paths verified.** pywebview (`webview_gui.py:79-82`) and Electron WS (`ws_gui.py:39/110`) reuse the same `JsApi`; the leading/optional `conversation_id` arg flows through both with no path-specific logic.
- **Restore timing.** Restore moves from once-at-startup (`app.py:423/1813`) to per-tab-open (`restore(cid)`), so reopening from the archive rehydrates that conversation's last 30 messages and history slice.

---

## 8. PHASED PLAN

Each phase is independently testable; earlier phases ship value without later UI.

**P1 — Schema + SessionManager + belief isolation (one visible tab).**
- DB: `conversations` table, `conversation_id` on `conversation_events`, namespaced belief/session keys, composite indexes (§2.1-2.3); conversation-CRUD methods (§2.4).
- Backend: `SessionManager`; thread `conversation_id` through the bridge → `_on_chat_message` → `_llm_chat_thread` → belief/trace/BDI (§3); one `LLMClient` with per-conversation history (§3.2). Auto-create default session (§7).
- UI: still one tab (MAIN CHAT), but it now carries the default `conversation_id`.
- **Test:** belief written in the default session persists under `beliefs:{id}`; `get_bdi_state(id)` reflects it; restart restores that session only. *Belief isolation is provable here even before multi-tab* by creating a second conversation via the CRUD API and confirming `beliefs:A` ≠ `beliefs:B` and no cross-injection in the prompt.

**P2 — Multi-tab UI.**
- `chat.js` render refactor: `activeChatArea()` resolver, class-based `.chat-area`, per-conversation streaming/active state (§4.1).
- `openChatTab(convId)` factory + 새 대화 button (§4.2); reverse bridge optional `conversation_id` (§4.1).
- Tab close = archive (`set_archived(cid, True)`), non-destructive (§5).
- **Test:** two tabs streaming simultaneously stay separate; belief A never shows in B's BDI; closing a tab keeps the conversation.

**P3 — Archive UI.**
- `archive` APPS tile + `archive_tab.js` + `#pane-archive` listing `list_conversations(include_archived=True)` with open/rename/delete; confirmed delete (§4.4, §5).
- **Test:** close → reopen from archive restores transcript + belief; delete removes row + events + belief keys; empty-state renders.

**P4 — Per-tab BDI button (replace LOG).**
- Remove LOG button/panel/`appendLog`; add per-tab BDI button → `openBdiTab(convId)`; `get_bdi_state(cid)` from JS (§4.3).
- **Test:** BDI button in tab A shows A's belief/decision; in B shows B's.

### BIGGEST RISK + de-risking
**Risk: chat render is single-`#chat-area` hardwired** — ~6 literal `getElementById('chat-area')` lookups (`chat.js:491/574/583/625/738/325`) plus 4-5 module-global streaming/active fields (`state.streaming*` `:12-22`, `vn.active` `:341`). A botched refactor breaks the one working chat for everyone.

De-risk: (1) Do P1 entirely behind the existing single tab — no render change, so the live UI is untouched while all backend isolation lands and is testable. (2) In P2, land the `activeChatArea()` resolver as a pure indirection first (it returns the same `#chat-area` while there's one pane), verify identical behavior, *then* introduce the second pane. (3) Keep the optional-arg / active-session-default in both the send and render bridges so any un-migrated call still hits the active conversation rather than erroring.

---

## REMAINING USER DECISIONS (flagged)
1. **LLMClient shape** — one client with per-conversation history (RECOMMENDED, passed-as-arg to avoid the concurrency hazard) vs N `LLMClient` instances. §3.2.
2. **Tab model** — pane-per-tab `#pane-chat-<id>` (RECOMMENDED, given the single-area-hardwired render) vs one chat-area with swapped content. §4.1.
3. **Proactive scope** — confirm: presence/cooldown stay GLOBAL; rhythm/greeting go PER-SESSION; proactive utterances target the **active** conversation (RECOMMENDED). §1.
4. **Belief storage form** — namespaced `beliefs:{id}` key (RECOMMENDED, zero impact on `user_mode.py`) vs dedicated `beliefs` table. §2.3.
5. **MAIN CHAT tab** — keep non-closable, or allow `×` like dynamic tabs. §4.2.

Key files: `main/conversation/conversation_state_tracker.py` (schema/tracker), `main/app.py` (`:353/1132/1346/1374/1432/1549/1602/1769/1813`), `main/llm/llm_client.py` (`:13/22/80/197`), `main/gui/webview_gui.py` (`:79/709-768`), `main/gui/ws_gui.py` (`:39/110`), `main/static/js/chat/chat.js` (`:12/325/441/491/670/772/813`), `main/static/js/tabs/terminal_tab.js` (`:25` factory template), `main/static/js/core/apps.js` (`:13/57` tile pattern), `main/static/js/tabs/fs_browser.js` (`:183` activatePane), `main/static/index.html` (`:102/121/137/148`).