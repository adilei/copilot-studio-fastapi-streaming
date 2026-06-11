# Copilot Studio FastAPI Streaming Proxy

A minimal [FastAPI](https://fastapi.tiangolo.com/) proxy + vanilla‑JS chat UI that streams
responses from a **Microsoft Copilot Studio** agent token‑by‑token over
**Server‑Sent Events (SSE)**.

The server authenticates to Copilot Studio with MSAL (device‑code flow, cached), opens a
conversation with the agent via the `microsoft-agents-copilotstudio-client` SDK, and relays
the agent's activity stream to the browser as SSE. The browser renders streaming text chunks
as they arrive.

```
Browser  ──fetch (SSE)──▶  FastAPI  ──CopilotClient──▶  Copilot Studio agent
   ▲                          │                              │
   └────── delta / message / informative / event ◀───────────┘
```

---

## Why this exists

Copilot Studio agents emit a **stream of activities**, not a single response. To render text
that "types out" as the model generates it, the client must understand the activity protocol
and reassemble incremental `delta` chunks. This sample shows a clean, deterministic way to do
that — routing purely by `streamId`, with **no content heuristics**.

---

## The streaming protocol

The SDK yields a sequence of `Activity` objects per turn. This proxy inspects each activity's
`type` and `channelData` and re‑emits it as a named SSE event (see `_classify_activity` in
`app.py`).

| SSE event     | Source activity                                   | Meaning                                   |
|---------------|---------------------------------------------------|-------------------------------------------|
| `informative` | `type: typing`, `channelData.streamType: informative` | Status text ("Searching…", "Generating…") |
| `delta`       | `type: typing`, `channelData.chunkType: delta`    | One incremental chunk of the answer text  |
| `message`     | `type: message`                                   | A complete message (final answer, greeting) |
| `event`       | `type: event`                                     | Reasoning / search‑result metadata        |
| `typing`      | `type: typing` (no chunk/stream hint)             | Plain typing indicator                    |
| `end`         | `type: end_of_conversation`                       | Conversation ended                        |

### How a streamed answer flows

1. A **stream‑start** `delta` arrives first: `streamSequence: 1`, **no `streamId`**, empty text.
   It is a control frame and carries no content.
2. Subsequent `delta` activities share a single **`streamId`** and carry incremental text
   (`'I'`, `'’m'`, `' sorry'`, …) with an increasing `streamSequence`.
3. A final `message` arrives with **`channelData.streamType: 'final'`** and the **same
   `streamId`**. Its `text` is the authoritative, complete answer.

```jsonc
// delta (typing)
{ "type": "typing",
  "channel_data": { "chunkType": "delta", "streamType": "streaming",
                    "streamId": "a60f70f2-…", "streamSequence": 8 },
  "text": "I" }

// final (message)
{ "type": "message",
  "channel_data": { "streamType": "final", "streamId": "a60f70f2-…" },
  "text": "…the complete answer…" }
```

A greeting (e.g. on `POST /api/conversations`) is just a `message` with a `streamId` but
**no preceding `delta` stream**.

### Client rendering rule (deterministic, no heuristics)

The browser (`static/index.html`) keeps a `Map` of bubbles keyed by `streamId`:

- **`delta`** — if it has no `streamId`, skip it (stream‑control frame). Otherwise append its
  text to the bubble for that `streamId`, creating the bubble on the first chunk.
- **`message`** — if its `streamId` matches an open streamed bubble, **finalize that bubble in
  place** with the authoritative `text`. Otherwise (greeting / non‑streamed) render a new bubble.
- **`informative`** — render as a transient status line.

Routing is driven entirely by `streamId` + `streamType` — there are no length comparisons,
substring matches, or message‑filtering heuristics.

> ⚠️ **Note on agent behavior:** Some agents emit a malformed `final` message (e.g. bogus echo
> text) and/or a duplicate non‑streamed `message`. Because finalization is keyed strictly to the
> streaming `streamId`, a well‑behaved agent renders cleanly. If your agent's `final` payload is
> unreliable, that is an agent‑side configuration issue, not a transport problem.

---

## Endpoints

| Method | Path                                          | Description                                   |
|--------|-----------------------------------------------|-----------------------------------------------|
| `POST` | `/api/conversations`                          | Start a conversation; streams greeting as SSE |
| `POST` | `/api/conversations/{conversation_id}/messages` | Send a message; streams the reply as SSE     |
| `GET`  | `/static/index.html`                          | The chat UI                                   |

Each streaming endpoint returns `text/event-stream` with `Cache-Control: no-cache` and
`X-Accel-Buffering: no` so chunks are flushed immediately.

---

## Setup

### 1. Prerequisites

- Python 3.10+
- An Azure AD **public client** app registration (for device‑code auth)
- A **published** Copilot Studio agent, and the app added to the agent's allowed‑applications
  list (otherwise calls fail with `D2EAccessDenied`)

### 2. Configure environment

```bash
cp env.TEMPLATE .env
# edit .env with your values
```

| Variable           | Description                                              |
|--------------------|----------------------------------------------------------|
| `APP_CLIENT_ID`    | Azure AD public‑client app (client) ID                   |
| `TENANT_ID`        | Azure AD tenant ID                                       |
| `ENVIRONMENT_ID`   | Power Platform environment ID hosting the agent          |
| `AGENT_IDENTIFIER` | The agent's schema name (e.g. `cr26e_GenInfo`)           |
| `PORT`             | (optional) server port, default `8000`                   |
| `TOKEN_CACHE_PATH` | (optional) MSAL token cache file, default `token_cache.bin` |

### 3. Install & run

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
```

On first run the server prints a device‑code login URL — complete it in a browser. The token
is cached, so subsequent runs start silently. Then open
[http://localhost:8000/static/index.html](http://localhost:8000/static/index.html).

---

## Project layout

```
app.py            FastAPI app: auth, conversation/message endpoints, SSE relay
config.py         ConnectionSettings loaded from environment
static/index.html Chat UI: SSE reader + streamId‑keyed rendering
env.TEMPLATE      Environment variable template
requirements.txt  Python dependencies
```

---

## Disclaimer

This is a demonstration sample, provided **as‑is and use at your own peril**. It is not an
officially supported Microsoft product. Activity shapes and `channelData` fields shown here
reflect observed behavior and may change as Copilot Studio evolves.
