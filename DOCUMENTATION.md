# Quince — Complete Developer Documentation (Macro to Micro)

> **Version:** `2.1.0` (`src/__init__.py`) | **Extension:** `0.1.0` (`extension/package.json`) | **Web Client:** `1.0.0` (`client/package.json`)  
> **Target Platform:** Windows 10/11 (64-bit) with Python 3.10+, Node.js 18+, and Google Chrome 116+ (Manifest V3)

Quince is a **local-first Windows AI agent runtime, hierarchical Model Context Protocol (MCP) tool server, Real-Time Screen Interaction (RTSI) browser automation system, desktop voice/GUI client, and React web interface**. It pairs with **Basket** (the parent agent runtime hosting LLM inference, ASR/STT, TTS, and long-term memory).

---

## Table of Contents

1. [Macro Architecture & System Boundaries](#1-macro-architecture--system-boundaries)
2. [Entrypoints & Network Port Map](#2-entrypoints--network-port-map)
3. [Hierarchical MCP Engine (`quince_mcp/`)](#3-hierarchical-mcp-engine-quince_mcp)
4. [Complete MCP Tool Reference (All 8 Domains)](#4-complete-mcp-tool-reference-all-8-domains)
5. [RTSI (Real-Time Screen Interaction) State Machine](#5-rtsi-real-time-screen-interaction-state-machine)
6. [Browser Bridge Server (`quince_mcp/bridge/`)](#6-browser-bridge-server-quince_mcpbridge)
7. [Chrome MV3 Extension (`extension/`)](#7-chrome-mv3-extension-extension)
8. [Windows Desktop Voice & GUI Client (`src/`)](#8-windows-desktop-voice--gui-client-src)
9. [React Web Frontend (`client/`)](#9-react-web-frontend-client)
10. [Testing, Evaluation & Benchmarking](#10-testing-evaluation--benchmarking)
11. [Configuration & Environment Variables Reference](#11-configuration--environment-variables-reference)
12. [Known Blindspots, Edge Cases & Architectural Gotchas](#12-known-blindspots-edge-cases--architectural-gotchas)

---

## 1. Macro Architecture & System Boundaries

Quince and Basket maintain a strict separation of concerns:
- **Basket (External Parent Runtime):** Owns LLM inference, conversation history, vector/long-term memory, Speech-to-Text (STT), and Text-to-Speech (TTS).
- **Quince (This Repository):** Owns the user interfaces (Desktop Voice/Tkinter GUI and React Web Client), Windows OS/hardware telemetry & controls, local file/productivity tools, the hierarchical MCP capability tree, the RTSI finite state machine, the localhost WebSocket bridge, and the Chrome MV3 extension.

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                         User & Windows Desktop                               │
│  • Push-to-Talk (Ctrl+Q) / Mic (16 kHz PCM16) / Speaker (24 kHz PCM16)       │
│  • Tkinter Desktop GUI (src/ui/gui.py) OR React Web UI (client/, :5173)      │
│  • Chrome 116+ with Quince MV3 Extension & Closed Shadow DOM HUD (Alt+Shift+Q)│
└───────────┬──────────────────────────┬───────────────────────────┬───────────┘
            │                          │                           │
   WASAPI / Hotkeys              HTTP / WS (:10010)         DOM & Events
            │                          │                           │
            ▼                          ▼                           ▼
┌───────────────────────┐   ┌─────────────────────┐   ┌────────────────────────┐
│ Desktop Client (src/) │   │ Web Client (client/)│   │ Chrome MV3 Extension   │
│ • QuinceClient        │   │ • useBasketSocket   │   │ • Background SW        │
│ • Status HTTP (:10000)│   │ • PcmStreamPlayer   │   │ • Main + Isolated CS   │
└───────────┬───────────┘   └──────────┬──────────┘   └───────────┬────────────┘
            │ WebSocket                │ WS / SSE / REST          │ WebSocket
            │ (ws://127.0.0.1:10010/ws)│                          │ (ws://127.0.0.1:7100/)
            ▼                          ▼                          ▼
┌─────────────────────────────────────────────────┐   ┌────────────────────────┐
│              Basket Agent Runtime               │   │  Quince Bridge Server  │
│  • LLM Inference + STT + TTS + Memory APIs      │   │  • Token + Origin Auth │
└───────────────────────┬─────────────────────────┘   │  • QuinceBridgeThread  │
                        │ MCP (HTTP/SSE/stdio)        └───────────┬────────────┘
                        ▼                                         │
┌─────────────────────────────────────────────────────────────────┴────────────┐
│                   Quince Hierarchical MCP Server (quince_mcp/)               │
│  • Single tool: navigate(tool_id, arguments)                                 │
│  • TOOL_TREE (8 domains) + RtsiMachine FSM + Risk Gate                       │
└───────────────────────────────────────┬──────────────────────────────────────┘
                                        │
                                        ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                   Windows Host & External APIs                               │
│  psutil • WMI (LibreHardwareMonitor) • pynvml • Win32 ctypes • PowerShell    │
│  DuckDuckGo • wttr.in • Wikimedia REST/Action APIs • Basket REST (:10010)    │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Entrypoints & Network Port Map

### Entrypoints
1. **`run.py`** — Launches the Desktop Voice Client (`QuinceClient`) in CLI or GUI mode, plus a lightweight asyncio HTTP health server.
   - Flags:
     - `--gui`: Launches `QuinceGUI` (Tkinter) on the main thread and runs `run_with_http(client, has_cli=False)` in a daemon thread (`QuinceClientThread`).
     - `--no-input`: Runs voice-only without the interactive terminal `[Quince] > ` input loop (`run_cli_input_loop`).
   - Windows AsyncIO Patch (`run.py:14-28`): Monkey-patches `BaseProactorEventLoop._close_self_pipe` to safely skip closing when `_ssock` is `None`.
   - CLI Commands: Typing `exit`, `quit`, or `:q` triggers `client.request_shutdown()`.
   - HTTP Health Server (`run_http_server`, `run.py:59-103`): Binds `QUINCE_SERVER_HOST` (`127.0.0.5`) and `QUINCE_SERVER_PORT` (`10000`), responding to any HTTP request with `200 OK` JSON (`status`, `service`, `name`, `host`, `port`, `basket_connected`) and `Access-Control-Allow-Origin: *`.
2. **`run_mcp.py`** — Launches the standalone `MCPServer("Quince MCP")` (`quince_mcp/server.py`).
   - Flags: `--transport` (`streamable-http` | `sse` | `stdio`, default `QUINCE_MCP_TRANSPORT` or `streamable-http`), `--host` (`QUINCE_MCP_HOST` or `127.0.0.5`), `--port` (`QUINCE_MCP_PORT` or `10010`), `--path` (`QUINCE_MCP_PATH` or `/mcp`).

### Port & Endpoint Map
| Service | Default Address | Protocol | Config Env Vars |
|---|---|---|---|
| Desktop Status HTTP API | `http://127.0.0.5:10000/` | HTTP/1.1 | `QUINCE_SERVER_HOST`, `QUINCE_SERVER_PORT` |
| Quince MCP Server | `http://127.0.0.5:10010/mcp` (or `/sse` / `stdio`) | MCP Streamable HTTP / SSE / stdio | `QUINCE_MCP_TRANSPORT`, `QUINCE_MCP_HOST`, `QUINCE_MCP_PORT`, `QUINCE_MCP_PATH` |
| Chrome Extension Bridge | `ws://127.0.0.1:7100/` | WebSocket (JSON v1) | `QUINCE_BRIDGE_HOST`, `QUINCE_BRIDGE_PORT` |
| Basket WebSocket (Voice/Chat) | `ws://127.0.0.1:10010/ws` | WebSocket (JSON + PCM16) | `BASKET_WS_URL`, `VITE_BASKET_WS_URL` |
| Basket HTTP API (Memory/Web UI) | `http://127.0.0.1:10010` | HTTP REST + SSE | `quince_mcp/core/configs.py`, `VITE_BASKET_API_URL` |
| Vite Dev Server (`client/`) | `http://127.0.0.1:5173` | HTTP | `client/vite.config.ts` |

---

## 3. Hierarchical MCP Engine (`quince_mcp/`)

### Server Initialization & Stdout Protection (`quince_mcp/server.py`, `quince_mcp/utils/logging_setup.py`)
- `quince_mcp/server.py:17` instantiates `mcp = MCPServer("Quince MCP")` (from `mcp.server.MCPServer`).
- Loggers `("websockets", "asyncio", "mcp")` have `propagate = False` and write exclusively to `sys.stderr` so JSON-RPC `stdio` transport is never corrupted.
- `quince_mcp/utils/logging_setup.py` provides `setup_logging()` (stderr `StreamHandler` + optional `RotatingFileHandler` of 2 MB × 3 backups, UTF-8, ISO-8601 timestamps) and `get_logger(name)`.
- At import time (`server.py:20-24`), `start_bridge()` is called (catching any exception so MCP startup never fails if bridge port is busy or disabled).

### `QuinceTool` Schema (`quince_mcp/schemas/tool.py`)
Every node in the capability tree is a `QuinceTool` dataclass:
- `tool_id: str` — Hierarchical ID delimited by `--` (e.g., `root--system--apps--launch-app`).
- `name: str` — Derived automatically as `tool_id.split("--")[-1]`.
- `description: str` — Human/LLM-facing description.
- `kind: Literal["category", "leaf"]` — Determines whether `navigate` opens a submenu or executes `handler`.
- `feedback: str` — Message returned on leaf execution (`""` default).
- `handler: Callable | None` — Sync or async callable. `execute(arguments)` awaits async handlers directly and runs sync handlers via `asyncio.to_thread(self.handler, **arguments)`.
- `arguments: dict[str, dict[str, Any]]` — JSON-schema-like parameter definitions.
- `required_arguments: list[str]` — Required parameter names.
- `choice: Literal["none", "auto", "required"]` — Default `"required"`.
- `children: list[QuinceTool]` — Subcategories or leaf tools (for `kind="category"`).
- `prereq_services: list[tuple[str, dict[str, Any], Callable]]` — Executed automatically during category discovery (`_describe_children`) via `quince_mcp/utils/execute.py` and attached under `child["prereq_results"][f"{service_id}_result"]` (used by `delete-memory` and `delete-command` to pre-fetch existing IDs).
- `hidden: bool` — Default `False`. Hidden tools (e.g., `root--browser--provide-answer`) are omitted from `_describe_children()` menus.

### Single Entrypoint: `navigate(tool_id, arguments)` (`quince_mcp/server.py:58-169`)
`navigate_impl(tool_id, arguments)` routes calls in strict order:
1. **Browser / RTSI (`tool_id == "root--browser"` or `tool_id.startswith("root--browser--")`):** Delegates to `get_rtsi_machine().handle(tool_id, arguments or {}, describe_root_fn=lambda: _describe_children(root))`.
2. **Terminate / Chat (`tool_id in ("terminate", "root--chat")`):** Best-effort `abort_active_session(outcome="terminated")`, returns `was_category_call=False, terminate=True`.
3. **Reset (`tool_id == "reset"`):** Best-effort `abort_active_session(outcome="reset")`, returns `_describe_children(root)` + `[terminate_summary]`, `was_category_call=True, terminate=False`.
4. **Unknown Tool:** Returns `error="unknown_tool", success=False, terminate=True`.
5. **Category (`tool.kind == "category"`):** Returns `_describe_children(tool)` + `[terminate_summary, reset_summary]`, `was_category_call=True, terminate=False`.
6. **Leaf (`tool.kind == "leaf"`):** Awaits `tool.execute(arguments or {})`, returns `result`, `was_category_call=False, terminate=False`, `children=[terminate_summary, reset_summary]`.

### Response Envelope (`quince_mcp/utils/message.py`)
`build_message(...)` produces:
```json
{
  "message": "Category contents",
  "result": null,
  "children": [],
  "was_category_call": true,
  "terminate": false,
  "success": true,
  "error": null
}
```
Any dict passed via `extra` is merged at the top level (used by RTSI for `rtsi`, `mode_prompt`, `speak`, `replaces`, `await_user`, `recoverable`, `rtsi_outcome`).

### Root Hierarchy (`quince_mcp/tool_tree.py`)
`root` (`kind="category"`) contains 8 top-level branches:
`root--chat`, `root--system`, `root--files`, `root--web`, `root--productivity`, `root--knowledge`, `root--memory`, `root--browser`.  
Control tools in `TOOL_TREE` (`quince_mcp/tools/util.py`): `terminate` and `reset`.

---

## 4. Complete MCP Tool Reference (All 8 Domains)

### 4.1 `chat` (`quince_mcp/tools/util.py`)
- `root--chat` (`leaf`): Direct conversational routing; ends the tool loop (`terminate=True`).

### 4.2 `browser` (`quince_mcp/tools/browser/tools.py` — 24 tools)
All `root--browser--*` tools are intercepted by `RtsiMachine` (calling `handlers._browser_tool_stub` directly raises `RuntimeError`):
- **READ:**
  - `list-tabs` ()
  - `refresh-page` (`scope?: "viewport" | "full"`)
  - `find-in-page` (`query*` maxLength 120, `max_results?: int 1..10`)
  - `read-text` (`ref?`, `max_chars?: int 500..12000`)
- **ACT (Tabs):**
  - `open-tab` (`url*` maxLength 2048, `active?: bool`)
  - `use-current-tab` ()
  - `switch-tab` (`tab_id*: int`)
  - `close-tab` (`tab_id*: int`)
- **ACT (Page):**
  - `navigate` (`action*: "goto"|"back"|"forward"|"reload"`, `url?`)
  - `click` (`ref*`, `click_type?: "single"|"double"|"right"`)
  - `type-text` (`ref*`, `text*` maxLength 2000, `clear?: bool`, `submit?: bool`) — also accepts legacy aliases `clear_first`, `press_enter`
  - `press-key` (`key*: "Enter"|"Tab"|"Escape"|"Backspace"|"Delete"|"ArrowDown"|"ArrowUp"|"ArrowLeft"|"ArrowRight"|"Home"|"End"|"PageDown"|"PageUp"|"Space"|"Ctrl+A"|"Cmd+A"`, `ref?`)
  - `scroll` (`direction*: "down"|"up"|"top"|"bottom"|"to_element"`, `pages?: number 0.1..5.0`, `container_ref?`, `ref?`)
  - `select-option` (`ref*`, `option*` maxLength 200)
  - `set-checked` (`ref*`, `checked*: bool`)
  - `hover` (`ref*`)
  - `fill-form` (`refs*: array[str] maxItems 8`, `values*: array[str] maxItems 8`)
  - `wait` (`seconds*: int 1..10`)
- **CONTROL:**
  - `record-comparison` (`comparison*` maxLength 280)
  - `continue` ()
  - `successful-termination` (`result_summary*` maxLength 300)
  - `unsuccessful-termination` (`reason*` maxLength 300)
  - `cross-question` (`question*` maxLength 200)
- **HIDDEN:**
  - `provide-answer` (`answer*`, `hidden=True`)

### 4.3 `files` (`quince_mcp/tools/files/` — 10 tools)
Path resolution (`_resolve_path`): empty/`.`/`~` maps to `USERPROFILE`; shortcuts `desktop`, `downloads`, `documents`, `pictures`, `music`, `videos` map to `USERPROFILE/<Name>`; expands env vars and `~`, then `.resolve()`.
- `list-directory` (`path?`, `include_hidden?: bool`) — `os.scandir`, dirs sorted first, capped at 100 items.
- `read-file` (`path*`, `max_chars?=4000`, `start_line?=1`) — UTF-8 (`errors="replace"`), slices from `start_line - 1`.
- `write-file` (`path*`, `content*`, `overwrite?=False`) — creates parent dirs; raises `FileExistsError` if exists and `not overwrite`.
- `append-file` (`path*`, `content*`) — creates parents and appends UTF-8.
- `search-files` (`pattern*`, `root_dir?`, `max_results?=25`) — recursive `glob.iglob`.
- `get-file-info` (`path*`) — size, created, modified, extension, `is_file`, `is_dir`.
- `make-directory` (`path*`) — `mkdir(parents=True, exist_ok=True)`.
- `copy-file` (`source*`, `destination*`) — `shutil.copytree` (dirs) or `shutil.copy2` (files).
- `move-file` (`source*`, `destination*`) — `shutil.move`.
- `delete-file` (`path*`) — `shutil.rmtree` (dirs) or `unlink()` (files).

### 4.4 `knowledge` (`quince_mcp/tools/knowledge/`, `quince_mcp/apis/wikimedia.py` — 3 exposed tools)
Subcategory `root--knowledge--wikipedia`:
- `wikipedia--search` (`query*`, `limit?: int 1..20`, default `5`)
- `wikipedia--summary` (`title*`)
- `wikipedia--page` (`title*`, `max_chars?: int 1000..30000`, default `12000`)

*(Note: `WikimediaClient` in `quince_mcp/apis/wikimedia.py` also implements `wikipedia_sections`, `wikipedia_section`, `wikipedia_random`, `wikipedia_geosearch`, `wikipedia_pageviews`, `wiktionary_search`, `wiktionary_entry`, `wikiquote_search`, `wikidata_search`, `wikidata_entity`, and `commons_search`, which are not currently wired into `knowledge/tools.py`.)*

### 4.5 `memory` (`quince_mcp/tools/memory/tools.py`, `quince_mcp/apis/basket.py` — 8 tools)
Backed by `BasketClient` (`http://127.0.0.1:10010/context/memory` and `/context/command`, `application="quince"`, timeout `5.0s`):
- `add-memory` (`memory*`, `is_temporary*: bool`)
- `get-all-memory` ()
- `delete-memory` (`memory-id*`, with `prereq_services` calling `get_all_memory`)
- `delete-all-memory` ()
- `add-command` (`command*`, `is_temporary*: bool`)
- `get-all-commands` ()
- `delete-command` (`command-id*`, with `prereq_services` calling `get_all_commands`)
- `delete-all-commands` ()

### 4.6 `productivity` (`quince_mcp/tools/productivity/` — 8 tools)
- **Notes (`root--productivity--notes`, 5 tools):**
  - Stored as `.md` files in `NOTES_DIRECTORY` (`quince_notes/`).
  - Path traversal guard rejects `/`, `\`, `.`, `..`, strips `[<>:"/\\|?*]`, and verifies `resolved_path.parent == resolved_root`.
  - `_resolve_note_path` tries exact match first, then `resolve_fuzzy_match` (`quince_mcp/util/fuzzy_search.py`, threshold `80.0`, ambiguity margin `6.0`).
  - Tools: `write-note` (`note_name*`, `content*`, `overwrite?=False` — rejects title-only body), `read-note` (`note_name*`), `list-notes` (), `edit-note` (`note_name*`, `operation*: "replace"|"append"|"prepend"|"replace_text"`, `content?`, `old_text?`, `new_text?`), `delete-note` (`note_name*`).
- **Timers (`root--productivity--timers`, 3 tools):**
  - Thread-safe in-memory `_timers` dict + daemon `threading.Timer` firing `_send_notification("Quince Timer", ...)`.
  - Tools: `set-timer` (`duration_seconds*: int 1..604800`, `label?="Timer"`), `list-timers` (), `cancel-timer` (`timer_id*`).

### 4.7 `system` (`quince_mcp/tools/system/` — 40 tools across 7 groups)
Windows-only (`os.name != "nt"` raises `RuntimeError` or returns error). Subprocess calls use `CREATE_NO_WINDOW`.
- **Top-level (`root--system--*`, 17 tools):**
  - `get-cpu-usage` (`psutil.cpu_percent(0.1)`), `get-cpu-temp` (WMI `root\LibreHardwareMonitor`, filters `amdcpu` sensors), `get-ram-usage` (`psutil.virtual_memory()`), `get-gpu-stats` (`gpu_name*: "NVIDIA GeForce RTX 3050 Laptop GPU" | "all"`, via `pynvml`), `get-battery-level`, `get-disk-usage` (`drive?`), `get-datetime`, `get-running-processes` (`filter_name?`), `get-system-uptime`, `get-os-info`, `get-env-var` (`name*`), `run-command` (`command*` — PowerShell `-NoProfile -NonInteractive`, `timeout=15s`), `empty-recycle-bin` (`Clear-RecycleBin`), `lock-workstation` (`user32.LockWorkStation`), `sleep-system` (`powrprof.dll,SetSuspendState`), `restart-system` (`shutdown /r /t 0 /f`), `shut-down-system` (`shutdown /s /t 0 /f`).
- **Apps (`root--system--apps--*`, 4 tools):** `launch-app` (`app_name*`, `arguments?` with alias map for `calc`, `notepad`, `code`/`vscode`, `chrome`/`browser`, `explorer`/`files`, `cmd`, `terminal` -> `wt.exe`, `powershell`, `paint`, `taskmgr`, `settings` -> `ms-settings:`, `control panel`, `spotify`), `kill-process` (`name_or_pid*`), `get-active-window`, `list-open-windows`.
- **Display (`root--system--display--*`, 3 tools):** `take-screenshot` (`filename?` -> `Pictures/Screenshots/*.png` via PowerShell `CopyFromScreen`), `minimize-all`, `get-display-info` (`GetSystemMetrics`).
- **Network (`root--system--network--*`, 4 tools):** `get-ip-info` (local + `api.ipify.org`), `ping-host` (`host*`, `count?=3`), `check-internet` (TCP `:53` to `1.1.1.1`/`8.8.8.8`), `get-wifi-status` (`netsh wlan`). *(Note: `_get_network_status` exists in `handlers.py` but is not registered in `tools.py`.)*
- **Clipboard (`root--system--clipboard--*`, 3 tools):** `get-clipboard`, `set-clipboard` (`text*`), `clear-clipboard` (Win32 `OpenClipboard` with 10×50ms retries, `CF_UNICODETEXT`).
- **Media (`root--system--media--*`, 8 tools):** `toggle-playback` (`0xB3`), `next-track` (`0xB0`), `previous-track` (`0xB1`), `stop` (`0xB2`), `volume-up` (`0xAF`), `volume-down` (`0xAE`), `toggle-mute` (`0xAD`), `set-volume` (`level*: int` clamped `0..100` via 50× down + `level//2`× up).
- **Notifications (`root--system--notifications--*`, 1 tool):** `send-notification` (`title*`, `message*` — PowerShell `NotifyIcon` 5s balloon).

### 4.8 `web` (`quince_mcp/tools/web/` — 4 tools)
- **SSRF Guard (`_validate_public_url`):** Used by `fetch-webpage` and `http-request`. Requires `http`/`https`; blocks `localhost`, `localhost.localdomain`, `*.local`, and any literal or DNS-resolved IP that is loopback, private, link-local, multicast, reserved, or unspecified.
- **Tools:**
  - `search` (`query*`, `max_results?=5` clamped `1..10`) — DuckDuckGo Instant Answer API + HTML scraper fallback with `/l/?uddg=` redirect unwrapping.
  - `fetch-webpage` (`url*`, `max_chars?=4000` clamped `500..20000`) — Strips scripts/styles/tags, extracts `<title>` and cleaned text.
  - `get-weather` (`location?=""`) — Queries `wttr.in/{loc}?format=j1` (3-day forecast) with `?format=3` fallback.
  - `http-request` (`url*`, `method?="GET"`, `body?`) — Supports `GET|POST|PUT|DELETE|PATCH`, reads up to 50 KB, auto-parses JSON responses.

---

## 5. RTSI (Real-Time Screen Interaction) State Machine

Located in `quince_mcp/rtsi/` (`machine.py`, `states.py`, `session.py`, `confirm.py`, `render.py`, `prompts.py`, `speech.py`) and formalized in `docs/RTSI_BASKET_CONTRACT.md`.

### States & Transitions (`states.py`, `machine.py`)
```
navigate("root--browser")
    │
    ▼
┌───────┐  open-tab / use-current-tab / switch-tab   ┌────────┐
│ ENTRY ├───────────────────────────────────────────►│ DECIDE │◄──────────────┐
└───────┘                                            └───┬────┘               │
                                                         │                    │
                     ┌───────────────────────────────────┼─────────────┐      │
                     │ (ACT tool)                        │ (READ tool) │      │
                     ▼                                   └─► stays in  │      │
              ┌─────────────┐                                DECIDE    │      │
              │   COMPARE   │  (skipped if judge_policy=="adaptive"    │      │
              └──────┬──────┘   and clean ACT without loop warning)    │      │
                     │ record-comparison                               │      │
                     ▼                                                 │      │
              ┌─────────────┐  continue                                │      │
              │    JUDGE    ├──────────────────────────────────────────┘      │
              └──────┬──────┘                                                 │
                     │ successful/unsuccessful-termination                    │
                     ▼                                                        │
              ┌─────────────┐                                                 │
              │    ENDED    │                                                 │
              └─────────────┘                                                 │
                                                                              │
  (Any confirmation_required or cross-question) ──► AWAITING_USER ────────────┘
                                                    (via provide-answer)
```

- **Session Limits (`session.py`, `BridgeSettings`):**
  - Only **one** active `RtsiSession` exists in `SessionManager`; re-entering `root--browser` marks the old session `outcome="superseded"`.
  - `max_steps = 40` (`RTSI_MAX_STEPS`), `max_duration_s = 900` (`RTSI_MAX_DURATION_S`), `idle_timeout_s = 600` (`RTSI_IDLE_TIMEOUT_S`).
  - `bad_call_counter >= 3` (out-of-state tool calls) -> terminates `"repeated_invalid"`.
  - `failure_streak >= 5` (consecutive `BridgeError`s) -> terminates `"failure_limit"`.
- **Stall / Repeat-Action Breaker (`machine.py`):**
  - Computes an MD5 signature of `tool_id|norm_args|url_path|generation` (excluding `confirm_token` and `expected_generation`).
  - Actions yielding `NO_EFFECT` or `no_visible_change` add `(tool_id, target_ref, state_fingerprint)` to `blocked_dead_actions`. Repeating a blocked dead action returns `error="repeated_dead_action", recoverable=True` until state changes, and terminates at `>= 5` repeats (`"repeat_limit"`).
  - Two consecutive `NO_EFFECT` actions set `session.recovery_directive` and inject `[RECOVERY]` into the observation.
- **Anti-Premature-Exit Guard (`machine.py`):**
  - `type-text` yielding `VALUE_CHANGED` sets `session.unsubmitted_search = True` (cleared on `NAVIGATED` or non-autocomplete `DOM_UPDATED`).
  - The first `successful-termination` while `unsubmitted_search` is `True` (and search intent is detected) is rejected once with `error="premature_exit_blocked", recoverable=True`.
- **Risk Gate & `AWAITING_USER` (`confirm.py`, `machine.py`):**
  - Triggered by `BridgeError("confirmation_required")` from the extension or `root--browser--cross-question`.
  - `build_confirmation_question(name, host, action_tool)` sanitizes element name (`[:40]`), maps via 36-verb `_VERB_TABLE`, and caps at 160 chars.
  - `parse_yes_no(answer)` matches `YES_WORDS` / `NO_WORDS`; empty or unrecognized defaults safely to `"no"`; mixed returns `"ambiguous"` (allows 1 retry with `AMBIGUOUS_RETRY_QUESTION`, then defaults to `"no"`).
  - `cross-question` answers are **never** logged to `session.history` or logs (privacy invariant).
- **Observation & Telemetry Rendering (`render.py`):**
  - `classify_causal_outcome` -> `NAVIGATED | DOM_UPDATED | VALUE_CHANGED | SCROLLED | NO_EFFECT`.
  - Observation header includes `[PAGE]`, `[VIEWPORT]` (scroll %, `AT TOP`/`AT BOTTOM`, `~above`/`~below`, inner `containers`), `[FOCUS]` (including `UNSUBMITTED` warning), and `[MODAL]` (hoisted dialog elements).
  - `render_state_change` caps output at `900` chars (8 items per DOM diff bucket) unless `RTSI_RETURN_RAW_STATE_CHANGE=true`.
  - `render_history` caps at 8 entries (first 2 + omitted marker + last 6).
- **Basket Integration Metadata (`extra`):**
  - `extra.rtsi`: `{session_id, state, step, max_steps, max_hops: max_steps * 3 + 10, observation_id}`.
  - `extra.mode_prompt`: `RTSI_MODE_PROMPT` (injected into Basket system prompt while RTSI is active).
  - `extra.replaces`: `"observation"` (tells Basket to discard previous raw snapshots).
  - `extra.speak`: Deterministic TTS cues (`"On it."`, `"Opening that."`, `"Taking a look at this page."`, `"Loading it."`).
  - `extra.await_user`: `{kind, question, timeout_s}` (`60` for confirmation, `120` for question).
  - `rtsi_outcome`: `{status, summary, steps, final_url, final_title}`.

---

## 6. Browser Bridge Server (`quince_mcp/bridge/`)

- **Configuration (`config.py`):**
  - Strict loopback enforcement: `QUINCE_BRIDGE_HOST` must start with `127.` or be `::1` / `localhost` (`ValueError` otherwise).
  - Token resolution: `QUINCE_BRIDGE_TOKEN` env var -> `quince_mcp/bridge/.bridge_token` file -> auto-generated `secrets.token_urlsafe(32)` written to `.bridge_token`.
- **Protocol (`protocol.py`):**
  - `PROTOCOL_VERSION = 1`, `MAX_FRAME_BYTES = 2 * 1024 * 1024` (2 MB).
  - Frames: `hello`, `hello_ack`, `request`, `response` (`ok: true|false`), `event`, `ping`, `pong`.
  - `RETRYABLE_CODES`: `extension_not_connected`, `bridge_timeout`, `bridge_disconnected`, `stale_ref`, `offscreen`.
- **Server (`server.py`):**
  - Runs `websockets.asyncio.server.serve` on `QuinceBridgeThread` (dedicated daemon thread & event loop); cross-loop calls from MCP use `asyncio.run_coroutine_threadsafe` + `asyncio.wrap_future`.
  - Auto-restarts up to 5 times within 60s before entering `unavailable:too_many_restarts`.
  - **Handshake:** Requires `Origin` header starting with `chrome-extension://` (and matching `QUINCE_BRIDGE_EXTENSION_ID` if configured); awaits `hello` within 5s; validates token with `hmac.compare_digest`. Close codes: `4401` (unauthorized), `4426` (version mismatch), `4001` (replaced by newer connection), `1009` (frame > 2 MB), `1011` (ping timeout).
  - **Keepalive:** Checks every 5s; if idle > 30s sends `ping`, closes if no `pong` within 10s.
  - **Method Timeouts:** `5s` (`session.*`, `bridge.status`), `8s` (`page.*`), `15s` (`act.*`), `20s` (`tabs.*`), `(seconds + 5)s` (`act.wait`).

---

## 7. Chrome MV3 Extension (`extension/`)

- **Build & Manifest (`esbuild.config.mjs`, `manifest.json`, `scripts/make-icons.mjs`):**
  - Targets `chrome116`, bundles 5 entrypoints (`background`, `content`, `main-world`, `popup`, `options`) into `extension/dist/`.
  - Permissions: `tabs`, `tabGroups`, `scripting`, `webNavigation`, `webRequest`, `alarms`, `storage`, optional `debugger`, host `http://*/*`, `https://*/*`.
  - Dual-world content scripts: `main-world.js` (`world: "MAIN"`, `run_at: "document_start"`) intercepts `window.alert`/`confirm`/`prompt` non-blockingly via `__quince_script_dialog` custom events; `content.js` (`document_idle`, isolated world) handles DOM inspection and actions.
  - Command `emergency-stop` bound to `Alt+Shift+Q`.
- **Background Service Worker (`extension/src/background/`):**
  - `bridge.ts`: Alternates between `127.0.0.1` and `127.0.0.5` (fast `150ms` fallback on host switch, then exponential backoff `1s..15s` with jitter).
  - `keepalive.ts`: 20s `ping` interval + `chrome.alarms` (`0.5` min) to keep the MV3 service worker alive/reconnecting.
  - `group.ts` & `tabs.ts`: Adopted tabs join a yellow `"Quince"` tab group (`controlledTabIds` in `chrome.storage.session`). Blocks `BLOCKED_SCHEMES` (`chrome:`, `edge:`, `about:`, `javascript:`, `data:`, etc.) and `blockedHosts` (`chromewebstore.google.com`, `chrome.google.com`). Redacts sensitive query params/hashes in `listTabs()`.
  - `net-idle.ts`: Tracks active HTTP(S) requests per tab via `chrome.webRequest` (pruning requests > 3s old).
  - `risk.ts`: Evaluates `SENSITIVE_WORDS_REGEX` (36+ risky action words), `sensitiveHosts`, and `isSubmit && hasSensitiveForm`. Issues 120s single-use `tok_...` confirmation tokens stored in `chrome.storage.session`.
  - `router.ts`: Enforces `paused` check, Risk Gate `inspect_target`, mutating-action `defer_capture` + `waitForNetIdle` + `act.finish_diff`, and full-page navigation recovery (`buildNavigationStateChange`).
- **Content Scripts (`extension/src/content/`):**
  - `state.ts`: `WeakRef`/`WeakMap` element registry (`e1, e2...` or `frameKey.e1`), generation counter, `unsubmittedEdit` tracker.
  - `snapshot.ts`: Traverses DOM + open `shadowRoot`s, skips `[data-quince-overlay]` and invisible elements (`checkVisibility`), detects scrollable containers, hoists `[role="dialog"]`/`[aria-modal="true"]`/`dialog[open]`, redacts sensitive inputs (`redact.ts`), and formats `[PAGE]`, `[VIEWPORT]`, `[FOCUS]`, `[MODAL]` under `max_chars`.
  - `overlay.ts`: Closed Shadow DOM (`mode: 'closed'`, `zIndex: 2147483647`) yellow border (`3px solid #f5b400`) + `"Quince is working"` pill.
  - `actions/*`: Hit-test occlusion check (`covered_by` error), `ensureInViewport`, React-compatible native `HTMLInputElement`/`HTMLTextAreaElement` value setter, `dispatchEnterWithFormFallback` (400ms DOM observer falling back to `form.requestSubmit()` / submit button click / `form.submit()`), semantic page/container scrolling, form filling, select/checkbox/hover.
- **Popup & Options (`popup/`, `options/`):**
  - `popup.ts`: Shows session status, pause/resume toggle, and per-tab release buttons.
  - `options.ts`: Configures `bridgePort`, `bridgeToken`, `riskGateEnabled`, `blockedHosts`, `sensitiveHosts`, with a live WebSocket `"Test Connection"` button.

---

## 8. Windows Desktop Voice & GUI Client (`src/`)

- **Threading & Async Model (`src/client.py`):**
  1. **Asyncio event loop (`_loop`)**: WebSocket session, `_receive_loop`, `run_device_watchdog`.
  2. **PortAudio C callbacks**: `Microphone._callback` (16 kHz mono PCM16, 640-sample / 40 ms blocks) & `PCMPlayer._callback` (24 kHz mono PCM16).
  3. **`keyboard` hook thread**: Global `PushToTalkHotkey` (`Ctrl+Q`), bridged via `asyncio.run_coroutine_threadsafe`.
  4. **`asyncio.to_thread` worker**: `_microphone_sender` drains `Microphone.queue` and streams binary frames.
  5. **Tkinter main thread** (in `--gui` mode): `QuinceGUI` polls `self._queue` every 50 ms.
- **Turn Tokens & Barge-In (`src/client.py`):**
  - `_turn_token` increments on every voice/text turn; `_pending_cancel_token` ensures stale `cancelled` events from Basket don't clear a newer turn.
  - Pressing `Ctrl+Q` during playback/thinking triggers `_interrupt_and_start_recording()`: if `_awaiting_user` is set, interrupts local playback and starts recording **without** sending `cancel`; otherwise sends `cancel`, interrupts `PCMPlayer`, and starts a new recording turn.
- **Audio Device Pinning & Watchdog (`src/audio/`):**
  - `devices.py` resolves devices by case-insensitive name and host API (`"Windows WASAPI"`).
  - `watchdog.py` polls every `5.0s` (`AUDIO_DEVICE_WATCHDOG_INTERVAL`) and reopens disconnected/re-enumerated devices.
- **Transport (`src/transport/`):**
  - `BasketConnection`: `websockets.connect` with `ping_interval=20`, `ping_timeout=20`, `connect_timeout=8.0`, exponential backoff (`1s..30s`, factor `2.0`).
  - `BasketEventHandler`: Dispatches binary PCM16 frames to `PCMPlayer` and JSON `BasketEvent`s (`stt.final`, `llm.token`, `llm.final`, `tts.started`, `tts.completed`, `rtsi.speak`, `rtsi.await_user`, `cancelled`, `pipeline.completed`, `error`).
- **UI (`src/ui/`):**
  - `theme.py` & `status.py`: Rich console theme (`PRIMARY=#F9768C`, `SECONDARY=#FFD71C`, `SCENT=#80A32C`), gradient ASCII banner, thread-safe `StatusLine`.
  - `gui.py`: Dark Tkinter window (`640x720`, Windows DWM dark title bar), streaming transcript, TTS toggle, turn/connection badges.
- **System Prompt (`src/prompts/system_prompt.py`):**
  - `DEFAULT_SYSTEM_PROMPT` enforces voice-first ear-oriented responses (no markdown/lists/emojis, spoken numbers, addresses user as `"Tony"`).

---

## 9. React Web Frontend (`client/`)

- **Stack:** React 18, TypeScript 5.6 (`strict`), Vite 5, Tailwind CSS 3 (`darkMode: 'class'`), `lucide-react`, `react-markdown` + `remark-gfm` + `remark-breaks`.
- **Fonts & Theme (`index.html`, `tailwind.config.ts`, `index.css`):**
  - Custom local fonts: `Host Grotesk` (`sans`), `Unbounded` (`display`), `Azeret Mono` (`mono`).
  - Custom `stone` & `quince` amber/leaf palettes; inline `<head>` script prevents FOUC using `localStorage.quince_theme_preference`, `prefers-color-scheme: dark`, or local hour (`>= 19 || < 6`).
- **Endpoint Resolution (`api/config.ts`):**
  - Uses `VITE_BASKET_API_URL`, `VITE_BASKET_WS_URL`, `VITE_QUINCE_API_URL`; automatically switches to `https://api.basket.jam` / `wss://api.basket.jam/ws` / `https://api.quince.jam` when served over HTTPS or on a `.jam` hostname.
- **Audio & WebSocket Runtime (`api/audio.ts`, `api/basketSocketState.ts`, `hooks/useBasketSocket.ts`):**
  - `startMicCapture` downsamples browser `AudioContext` Float32 audio (`ScriptProcessorNode(4096)`) to 16 kHz Int16 PCM chunks.
  - `PcmStreamPlayer` schedules incoming 24 kHz PCM16 frames gaplessly on Web Audio with 15 ms lead-in and instant `stopAll()` for barge-in.
  - `turnRuntimeReducer` tracks `TurnPhase` (`idle | listening | transcribing | thinking | rtsi | awaiting_user | speaking`), `rtsiSteps`, `spokenPhrases`, and `awaitUser`. Notably, `tts.completed` is a no-op so multi-burst RTSI turns remain active until `pipeline.completed`.
  - `sendText` falls back to `POST /chat/text` SSE (`streamTextChatSse`) if the WebSocket is disconnected.
- **UI & Contexts (`components/`, `context/`, `hooks/`):**
  - Contexts: `ThemeContext`, `SoundContext` (5 SFX in `public/sfx/`: `scroll`, `enter`, `back`, `failed`, `notification`), `ToastContext` (max 4 toasts, 3600 ms).
  - Persistence: `useConversations` (`quince_conversations_v1`, grouped into `Pinned`, `Today`, `Yesterday`, `Previous 7 Days`, `Older`) & `useSettings` (`quince_settings_v1`, voice normalized to `"jane"`).
  - Components: `Navbar`, `Sidebar`, `WelcomeEmptyState`, `ComposerDock`, `MessageThread`, `MarkdownRenderer` (`safeUrlTransform` blocking `javascript:`/`vbscript:`/`data:`), `RtsiTimelineCard`, `AwaitUserCard`, `SearchModal` (`Ctrl+K`), `SettingsModal`.
  - Global Shortcuts: `Ctrl/Cmd+K` (Search), `Ctrl/Cmd+Shift+O` (New chat), `Ctrl/Cmd+B` (Sidebar), `Esc` (Close modals / cancel turn), `Y`/`N` (Approve/decline pending `AwaitUserCard` confirmation).

---

## 10. Testing, Evaluation & Benchmarking

| Suite / Tool | Command | Coverage |
|---|---|---|
| **Python Unit & Integration** | `pytest tests -v` | 12 test files (`pytest.ini`: `asyncio_mode=auto`). Covers arg translation, WS bridge handshake, desktop client RTSI/barge-in, confirmation & cross-question flows, snapshot/diff rendering, RTSI FSM & guards, multi-step trajectories, SSRF/risk-gate/injection safety, MCP `navigate_impl`, system/files/web/productivity/knowledge/memory tools, and golden tool tree (`tests/golden/baseline_tool_tree.json`). Pass `--live` (`tests/conftest.py`) to enable live Chrome+Basket+LLM tests. |
| **Deterministic Eval Suite** | `python -m tests.eval_suite` | 13 deterministic RTSI & tool tasks measuring `pass_at_1`, `avg_hops`, `recovery_rates`, `arg_validity_rate`, `p50_latency_ms`, `p95_latency_ms`. |
| **Extension DOM Tests** | `cd extension && npm test` | Node `--test` + `esbuild` + `tests/dom-shim.mjs`: 6 tests covering React-like input typing + form submit, viewport/scroll/container_ref, modal hoisting + Escape, `findInPage` counts, sensitive field redaction, and `evaluateRisk` + single-use tokens. |
| **Web Client Tests** | `cd client && npm test` | `vitest run` (jsdom): audio downsampling/decoding, conversation grouping, endpoint resolution, `turnRuntimeReducer`, `MarkdownRenderer` XSS guard, `AwaitUserCard`, `RtsiTimelineCard`, `Navbar`, and WS stability. |
| **Performance Benchmark** | `python test_rtsi_performance.py` | Benchmarks tool dispatch (5,000 iters), 8 system tools, file CRUD, live web tools, 500 RTSI FSM cycles (2,500 transitions), and live endpoint probes, outputting a 0–100 scorecard. |
| **Manual Interactive CLI** | `python -m tests.manual_cli` | Basket-less interactive REPL calling `navigate_impl("root--browser", ...)` directly. |

---

## 11. Configuration & Environment Variables Reference

### Root `.env` (`.env.example` + `src/config.py` + `quince_mcp/bridge/config.py`)
- **Basket & Desktop Status:** `BASKET_WS_URL` (`ws://127.0.0.1:10010/ws`), `QUINCE_SERVER_HOST` (`127.0.0.5`), `QUINCE_SERVER_PORT` (`10000`), `APPLICATION` (`quince`), `LOG_LEVEL` (`INFO`).
- **WebSocket Reconnect:** `WS_PING_INTERVAL` (`20`), `WS_PING_TIMEOUT` (`20`), `WS_MAX_SIZE` (`None`), `WS_CONNECT_TIMEOUT` (`8.0`), `WS_RECONNECT` (`true`), `WS_RECONNECT_INITIAL_DELAY` (`1.0`), `WS_RECONNECT_MAX_DELAY` (`30.0`), `WS_RECONNECT_BACKOFF` (`2.0`), `WS_RECONNECT_MAX_ATTEMPTS` (`0`).
- **Audio & Input:** `PUSH_TO_TALK_HOTKEY` (`ctrl+q`), `AUDIO_SAMPLE_RATE` (`16000`), `AUDIO_CHANNELS` (`1`), `AUDIO_SAMPLE_WIDTH` (`2`), `AUDIO_BLOCKSIZE` (`640`), `AUDIO_HOST_API` (`Windows WASAPI`), `AUDIO_INPUT_HOST_API`, `AUDIO_OUTPUT_HOST_API`, `AUDIO_INPUT_DEVICE`, `AUDIO_OUTPUT_DEVICE`, `AUDIO_FALLBACK_TO_DEFAULT` (`false`), `AUDIO_WASAPI_EXCLUSIVE` (`false`), `AUDIO_WASAPI_AUTO_CONVERT` (`true`), `AUDIO_INPUT_LATENCY` (`low`), `AUDIO_OUTPUT_LATENCY` (`low`), `AUDIO_INPUT_GAIN` (`1.0`), `AUDIO_DEVICE_WATCHDOG_INTERVAL` (`5.0`).
- **STT / LLM / TTS:** `STT_PROMPT`, `STT_STREAM` (`true`), `LLM_MODEL`, `LLM_TEMPERATURE` (`0`), `LLM_TOP_P` (`1.0`), `LLM_MAX_TOKENS` (`1000`), `LLM_SEED` (`42`), `LLM_SYSTEM_PROMPT`, `LLM_ABSTRACTED` (`true`), `TTS_VOICE` (`eve`), `TTS_TEMPERATURE` (`0.75`), `TTS_SAMPLE_RATE` (`24000`), `TTS_CHANNELS` (`1`), `TTS_SAMPLE_WIDTH` (`2`).
- **MCP & Bridge:** `QUINCE_MCP_TRANSPORT` (`streamable-http`), `QUINCE_MCP_HOST` (`127.0.0.5`), `QUINCE_MCP_PORT` (`10010`), `QUINCE_MCP_PATH` (`"/mcp"`), `QUINCE_BRIDGE_ENABLED` (`true`), `QUINCE_BRIDGE_HOST` (`127.0.0.1`), `QUINCE_BRIDGE_PORT` (`7100`), `QUINCE_BRIDGE_TOKEN`, `QUINCE_BRIDGE_EXTENSION_ID`.
- **RTSI:** `RTSI_SNAPSHOT_MAX_CHARS` (`6000`), `RTSI_MAX_STEPS` (`40`), `RTSI_MAX_DURATION_S` (`900`), `RTSI_IDLE_TIMEOUT_S` (`600`), `RTSI_JUDGE_POLICY` (`always`), `RTSI_MERGE_COMPARE_JUDGE` (`false`), `RTSI_RISK_GATE` (`on`), `RTSI_TERMINATION_ENDS_LOOP` (`false`), `RTSI_RETURN_RAW_STATE_CHANGE` (`false`).

### Web Client `.env` (`client/.env.example`)
- `VITE_BASKET_API_URL` (`http://127.0.0.1:10010`)
- `VITE_BASKET_WS_URL` (`ws://127.0.0.1:10010/ws`)
- `VITE_QUINCE_API_URL` (`http://127.0.0.5:10000`)

---

## 12. Known Blindspots, Edge Cases & Architectural Gotchas

This section documents subtle behaviors, unimplemented flags, hardcoded assumptions, and security boundaries discovered directly in the source code:

1. **Duplicate Stale Config (`src/audio/config.py`):** Unreferenced duplicate of `src/config.py` with different defaults (`LLM_TEMPERATURE=0.6`, `LLM_MAX_TOKENS=180`, `LLM_SEED=None`, `TTS_VOICE="jane"`, `TTS_TEMPERATURE=0.5`).
2. **Unused `AUDIO_INPUT_GAIN` (`src/config.py:99`):** Defined in `AudioSettings` (`1.0`), but `Microphone._callback` forwards `bytes(indata)` unmodified.
3. **Audio Fallback & Watchdog Lockout (`src/audio/microphone.py`, `player.py`, `devices.py`):** If a pinned device is found (`_device_index is not None`) but fails to open, Attempt 3 falls back to system default (`device=None`) even when `AUDIO_FALLBACK_TO_DEFAULT=false`. Once `device_index` becomes `None`, `device_still_matches(None, ...)` returns `True` forever, so the watchdog never recovers back to the pinned device.
4. **Hotkey Modifier Hardcoding (`src/input/hotkey.py`):** `QuinceClient` extracts only the final key from `PUSH_TO_TALK_HOTKEY`, while `PushToTalkHotkey` hardcodes `keyboard.is_pressed("ctrl")` and `_CTRL_NAMES`. Changing the env var to `alt+space` will still require `Ctrl`.
5. **Desktop GUI Gaps (`src/ui/gui.py`, `src/ui/status.py`):**
   - `QuinceGUI._update_status` lacks an `"awaiting_user"` branch and falls back to `"IDLE"`.
   - The GUI hotkey hint hardcodes `[ Ctrl + Q ]`.
   - `StatusLine` contains `breathe()` and `refresh_per_second` scaffolding, but prints discrete status lines instead of an animated bar.
6. **Extension Overlay "Stop" Button (`extension/src/content/overlay.ts` vs `background/index.ts`):** Clicking `"Stop"` on the in-page HUD sends `chrome.runtime.sendMessage({ type: 'abort' })`, but `background/index.ts` has no `chrome.runtime.onMessage` handler for `'abort'`—only the `Alt+Shift+Q` keyboard shortcut (`chrome.commands.onCommand`) calls `abortSession()`.
7. **Extension Popup Status Pill (`extension/src/popup/popup.ts`):** `#status-pill` defaults to `"Disconnected"` in `popup.html` and is never updated by `popup.ts`.
8. **Extension Watch Script (`extension/package.json` vs `esbuild.config.mjs`):** `npm run watch` passes `--watch`, but `esbuild.config.mjs` executes a single `esbuild.build()` without inspecting `process.argv`.
9. **Unimplemented `RTSI_MERGE_COMPARE_JUDGE` (`quince_mcp/rtsi/machine.py:838`):** Setting `RTSI_MERGE_COMPARE_JUDGE=true` has no effect in this version.
10. **Files & System Security Boundaries (`quince_mcp/tools/files/`, `system/`):**
    - `files` handlers (`_resolve_path`) have **no workspace sandbox**; relative `../` or absolute paths resolve anywhere on the filesystem (verified by `tests/test_safety_and_injection.py`).
    - `root--system--run-command` executes arbitrary PowerShell without a command allowlist/blocklist.
11. **Hardware-Specific & Host-Specific Hardcoding:**
    - `get-cpu-usage` hardcodes `"cpu_name": "Ryzen 7 5800H"`; `get-cpu-temp` queries `root\LibreHardwareMonitor` for `amdcpu` sensors; `get-gpu-stats` restricts `gpu_name` enum to `"NVIDIA GeForce RTX 3050 Laptop GPU" | "all"`.
    - `quince_mcp/tools/productivity/handlers.py:11` hardcodes `NOTES_DIRECTORY` to an absolute developer path (`C:\Users\ADMIN\OneDrive\CODES\Projects\Projects\Basket\fruits\quince\quince_notes`).
    - `src/prompts/system_prompt.py` hardcodes the user's name as `"Tony"`.
12. **Unexposed Capabilities:** `WikimediaClient` implements 11 additional Wikimedia/Wiktionary/Wikiquote/Wikidata/Commons methods not exposed in `knowledge/tools.py`, and `system/handlers.py` defines `_get_network_status` which is not registered in `system/tools.py`.
13. **Web Client Forced TTS Voice (`client/src/api/basket.ts`, `hooks/useSettings.ts`):** `fetchTtsAudio` and `useSettings` force `voice: 'jane'` regardless of `TTS_VOICE` in `.env` (which defaults to `"eve"` for the desktop client).
14. **Default Port Alignment Note:** `run_mcp.py` defaults to port `10010` (`127.0.0.5:10010`), while `src/config.py` and `quince_mcp/apis/basket.py` also default Basket to `10010` (`127.0.0.1:10010`), and `tests/eval_suite.py` / `test_rtsi_performance.py` probe Basket on `7000` and Quince MCP on `7004`. Always ensure `QUINCE_MCP_PORT` and `BASKET_WS_URL` do not collide on the same loopback IP/port when running both locally.
