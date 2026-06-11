import logging
import uvicorn
from os import environ, path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from msal import PublicClientApplication, SerializableTokenCache
from pydantic import BaseModel

from microsoft_agents.copilotstudio.client import CopilotClient

from config import AppConnectionSettings

load_dotenv(path.join(path.dirname(__file__), ".env"))

logger = logging.getLogger(__name__)

# --- Configuration ---

settings = AppConnectionSettings()
copilot_scope = CopilotClient.scope_from_settings(settings)
TOKEN_SCOPES = [copilot_scope]

# --- MSAL public client with token cache ---

_token_cache = SerializableTokenCache()
_cache_path = environ.get("TOKEN_CACHE_PATH", path.join(path.dirname(__file__), "token_cache.bin"))

if path.exists(_cache_path):
    with open(_cache_path, "r") as f:
        _token_cache.deserialize(f.read())

_msal_app = PublicClientApplication(
    settings.app_client_id,
    authority=f"https://login.microsoftonline.com/{settings.tenant_id}",
    token_cache=_token_cache,
)


def _save_cache():
    if _token_cache.has_state_changed:
        with open(_cache_path, "w") as f:
            f.write(_token_cache.serialize())


def acquire_token() -> str:
    """Get a token silently from cache, or fall back to device code flow."""
    accounts = _msal_app.get_accounts()
    if accounts:
        result = _msal_app.acquire_token_silent(TOKEN_SCOPES, account=accounts[0])
        if result and "access_token" in result:
            return result["access_token"]

    # Device code flow — prints a URL + code to the terminal
    flow = _msal_app.initiate_device_flow(scopes=TOKEN_SCOPES)
    if "user_code" not in flow:
        raise RuntimeError(f"Failed to initiate device flow: {flow}")

    print("\n" + "=" * 60)
    print(flow["message"])
    print("=" * 60 + "\n")

    result = _msal_app.acquire_token_by_device_flow(flow)
    _save_cache()

    if "access_token" in result:
        return result["access_token"]

    raise RuntimeError(f"Authentication failed: {result.get('error_description', result)}")


# --- Authenticate at startup ---

print("Authenticating...")
_access_token = acquire_token()
print("Authenticated successfully.\n")

# --- FastAPI app ---

app = FastAPI(title="Copilot Studio Streaming Proxy")
app.mount("/static", StaticFiles(directory="static"), name="static")


class MessageRequest(BaseModel):
    text: str


def _classify_activity(activity) -> str:
    """Return an SSE event name based on channel_data hints."""
    channel_data = activity.channel_data or {}
    if activity.type == "typing":
        if channel_data.get("chunkType") == "delta":
            return "delta"
        if channel_data.get("streamType") == "informative":
            return "informative"
        return "typing"
    if activity.type == "message":
        return "message"
    if activity.type == "event":
        return "event"
    if activity.type == "end_of_conversation":
        return "end"
    return activity.type


async def _stream_activities(client: CopilotClient, activities_iter):
    """Yield SSE-formatted lines from a CopilotClient async iterator."""
    async for activity in activities_iter:
        event_name = _classify_activity(activity)
        channel_data = activity.channel_data or {}

        # Log raw activity to console for debugging
        text_preview = (activity.text or "")[:100]
        print(f"  [{event_name}] type={activity.type} channelData={channel_data} text={text_preview!r}")

        data = activity.model_dump_json(exclude_unset=True)
        yield f"event: {event_name}\ndata: {data}\n\n"


def _get_client() -> CopilotClient:
    global _access_token
    # Try to refresh silently
    accounts = _msal_app.get_accounts()
    if accounts:
        result = _msal_app.acquire_token_silent(TOKEN_SCOPES, account=accounts[0])
        if result and "access_token" in result:
            _access_token = result["access_token"]
            _save_cache()
    return CopilotClient(settings, _access_token)


# --- Endpoints ---


@app.post("/api/conversations")
async def start_conversation():
    """Start a new conversation. Streams back greeting activities as SSE."""
    print("\n>>> START CONVERSATION")
    client = _get_client()
    return StreamingResponse(
        _stream_activities(client, client.start_conversation()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/conversations/{conversation_id}/messages")
async def send_message(conversation_id: str, body: MessageRequest):
    """Send a message in an existing conversation. Streams back response activities as SSE."""
    print(f"\n>>> MESSAGE [{conversation_id}]: {body.text!r}")
    client = _get_client()
    return StreamingResponse(
        _stream_activities(client, client.ask_question(body.text, conversation_id)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    port = int(environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
