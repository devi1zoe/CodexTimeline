"""Historical V4 WebSocket capture proxy, with portable publication fixes.

Raw request/response bodies and websocket_text_raw.jsonl are intentionally NOT
redacted. Keep captures private and publish only independently reviewed copies.
This proxy forwards credentials supplied by its client; it does not load tokens.

Publication fixes: environment configuration, import-safe startup, response-ID
tracking, reasoning classification, and HTTP header preservation. Raw forwarded
WebSocket frames remain unchanged.
"""

import asyncio
import itertools
import json
import html
import os
from urllib.parse import urlsplit
from datetime import datetime
from pathlib import Path

from aiohttp import (
    web,
    ClientSession,
    ClientTimeout,
    WSMsgType,
    WSServerHandshakeError,
)

# ============================================================
# Basic configuration
# ============================================================

UPSTREAM_HTTP = "https://chatgpt.com"
UPSTREAM_WS = "wss://chatgpt.com"

NETWORK_PROXY = os.environ.get("CODEX_CAPTURE_NETWORK_PROXY", "").strip() or None

LISTEN_HOST = os.environ.get("CODEX_CAPTURE_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("CODEX_CAPTURE_LISTEN_PORT", "8787"))

# Save OpenAI -> Codex text frames to JSONL as well.
SAVE_OPENAI_RESPONSES = True

# Show both directions in terminal.
PRINT_CODEX_CONTENT = True
PRINT_OPENAI_CONTENT = True
GREEN="\033[92m"
CYAN="\033[96m"
RESET="\033[0m"

WS_COUNTER = itertools.count(1)

# Create one log folder per program run beside this script.
RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
BASE_DIR = Path(__file__).resolve().parent
LOG_ROOT = Path(os.environ.get("CODEX_CAPTURE_LOG_ROOT", str(BASE_DIR / "logs_v4")))
LOG_ROOT = LOG_ROOT.expanduser()
LOG_DIR = LOG_ROOT / RUN_ID
REQUEST_DIR = LOG_DIR / "requests"
RESPONSE_DIR = LOG_DIR / "responses_raw"
READABLE_DIR = LOG_DIR / "responses_readable"
META_DIR = LOG_DIR / "meta"

EVENT_LOG = LOG_DIR / "events.log"
ANSI_LOG = LOG_DIR / "console_ansi.log"
HTML_LOG = LOG_DIR / "console.html"
RAW_TIMELINE_LOG = LOG_DIR / "websocket_text_raw.jsonl"
ASSEMBLED = {}
ACTIVE_RESPONSE_IDS = {}
ITEM_RESPONSE_IDS = {}
RAW_LOG_LOCK = asyncio.Lock()
SESSION_KEY = web.AppKey("upstream_session", ClientSession)

HOP_BY_HOP_HEADERS = {
    "host",
    "connection",
    "content-length",
    "transfer-encoding",
    "upgrade",
    "proxy-connection",
    "accept-encoding",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-accept",
    "sec-websocket-protocol",
    "keep-alive",
    "te",
    "trailer",
    "proxy-authenticate",
    "proxy-authorization",
}

# ============================================================
# Logging helpers
# ============================================================

def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def event(message):
    line = f"[{now_text()}] {message}"
    print(line)

    with EVENT_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def parse_payload(text):
    """Parse for readable files without redacting or modifying raw captures."""
    try:
        return True, json.loads(text)
    except (TypeError, ValueError):
        return False, text


def error_summary(exc):
    # Exception repr can contain request headers, including Authorization.
    status = getattr(exc, "status", None)
    return type(exc).__name__ + (f" (status={status})" if isinstance(status, int) else "")


def proxy_display():
    if not NETWORK_PROXY:
        return None
    parsed = urlsplit(NETWORK_PROXY)
    host = parsed.hostname or "configured-proxy"
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port else "")


def write_json(path, obj):
    with path.open("w", encoding="utf-8") as f:
        json.dump(
            obj,
            f,
            ensure_ascii=False,
            indent=2,
        )
        f.write("\n")


def append_jsonl(path, obj):
    with path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                obj,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )


def _color_class(color):
    return {GREEN: "green", CYAN: "cyan"}.get(color, "plain")

def colored_print(color, text):
    output = f"{color}{text}{RESET}"
    print(output)
    with ANSI_LOG.open("a", encoding="utf-8") as f:
        f.write(output + "\n")
    if not HTML_LOG.exists():
        HTML_LOG.write_text(
            "<!doctype html><meta charset='utf-8'><title>Codex Proxy V4</title>"
            "<style>body{background:#111318;color:#ddd;font-family:Consolas,monospace;padding:18px}"
            ".green{color:#69db7c}.cyan{color:#66d9ef}.plain{color:#ddd}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0}</style><pre>",
            encoding="utf-8",
        )
    with HTML_LOG.open("a", encoding="utf-8") as f:
        f.write(f'<span class="{_color_class(color)}">{html.escape(str(text))}</span>\n')

def assemble_openai_response(ws_id, text):
    """Create a human-readable view from streaming events without duplicating DONE text."""
    try:
        obj = json.loads(text)
    except Exception:
        return
    if not isinstance(obj, dict):
        return

    typ = str(obj.get("type", "unknown"))
    response = obj.get("response") if isinstance(obj.get("response"), dict) else {}
    item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
    item_id = obj.get("item_id") or item.get("id")
    explicit_rid = response.get("id") or obj.get("response_id")
    rid = str(explicit_rid or ITEM_RESPONSE_IDS.get((ws_id, item_id))
              or ACTIVE_RESPONSE_IDS.get(ws_id) or "unknown")
    if explicit_rid:
        ACTIVE_RESPONSE_IDS[ws_id] = rid
    if item_id and rid != "unknown":
        ITEM_RESPONSE_IDS[(ws_id, item_id)] = rid
    key = (ws_id, rid)
    state = ASSEMBLED.setdefault(key, {
        "ws_id": ws_id, "response_id": rid, "events": 0, "event_types": {},
        "text": {}, "reasoning": {}, "tools": [], "completed": False,
    })
    state["events"] += 1
    state["event_types"][typ] = state["event_types"].get(typ, 0) + 1
    content_index = obj.get("content_index", obj.get("summary_index", "-"))
    outkey = f"{obj.get('item_id','item')}:{obj.get('output_index','-')}:{content_index}"
    low = typ.lower()

    if "reasoning" in low and low.endswith(".delta"):
        delta = obj.get("delta")
        if isinstance(delta, str):
            state["reasoning"][outkey] = state["reasoning"].get(outkey, "") + delta
    elif "output_text.delta" in low or low.endswith("text.delta"):
        delta = obj.get("delta")
        if isinstance(delta, str):
            state["text"][outkey] = state["text"].get(outkey, "") + delta
    elif low.endswith(".done"):
        # DONE repeats streamed text; use it only when no delta was captured.
        final_text = obj.get("text") or obj.get("output_text")
        bucket = state["reasoning"] if "reasoning" in low else state["text"]
        if isinstance(final_text, str) and final_text and not bucket.get(outkey):
            bucket[outkey] = final_text

    if any(x in low for x in ("tool_call", "function_call", "computer", "shell", "command", "mcp")):
        state["tools"].append(obj)
    if "response.completed" in low:
        state["completed"] = True

    safe_rid = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in rid)[:80]
    stem = READABLE_DIR / f"ws_{ws_id:03d}_response_{safe_rid}"
    assistant_text = "\n".join(v for _, v in sorted(state["text"].items()) if v)
    reasoning_text = "\n".join(v for _, v in sorted(state["reasoning"].items()) if v)
    write_json(stem.with_suffix('.json'), {
        **{k:v for k,v in state.items() if k not in ("text","reasoning")},
        "assistant_output": assistant_text,
        "reasoning_or_summary": reasoning_text,
    })
    parts = [f"WS-{ws_id:03d}", f"Response ID: {rid}", f"Events: {state['events']}", ""]
    if assistant_text:
        parts += ["===== ASSISTANT OUTPUT =====", assistant_text, ""]
    if reasoning_text:
        parts += ["===== REASONING / SUMMARY =====", reasoning_text, ""]
    if state["tools"]:
        parts += ["===== TOOL EVENTS =====", json.dumps(state["tools"], ensure_ascii=False, indent=2), ""]
    stem.with_suffix('.txt').write_text("\n".join(parts), encoding='utf-8')
    if state["completed"]:
        ASSEMBLED.pop(key, None)
        if ACTIVE_RESPONSE_IDS.get(ws_id) == rid:
            ACTIVE_RESPONSE_IDS.pop(ws_id, None)
        for item_key in [k for k, v in ITEM_RESPONSE_IDS.items() if k[0] == ws_id and v == rid]:
            ITEM_RESPONSE_IDS.pop(item_key, None)

def pretty_payload(text):
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        return text

async def append_raw_text_frame(ws_id, direction, seq, text, size):
    """Append every WebSocket TEXT frame in observed order without altering payload."""
    record = {
        "timestamp": now_text(),
        "ws_id": ws_id,
        "direction": direction,
        "seq": seq,
        "bytes": size,
        "payload": text,
    }
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    async with RAW_LOG_LOCK:
        with RAW_TIMELINE_LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def print_frame_content(ws_id, direction, text, size):
    color = GREEN if direction == "CODEX -> OPENAI" else CYAN
    arrow = "CODEX >>> OPENAI" if direction == "CODEX -> OPENAI" else "OPENAI >>> CODEX"
    colored_print(color, "=" * 70)
    colored_print(color, f"WS-{ws_id:03d} | {arrow} | {size} bytes")
    colored_print(color, pretty_payload(text))
    colored_print(color, "=" * 70)

def strip_hop_headers(headers, blocked):
    # RFC connection-nominated headers also apply to this one connection only.
    connection_tokens = {
        token.strip().lower()
        for value in headers.getall("Connection", [])
        for token in value.split(",")
    }
    excluded = blocked | connection_tokens
    return [(key, value) for key, value in headers.items() if key.lower() not in excluded]


def make_upstream_headers(request):
    return strip_hop_headers(request.headers, HOP_BY_HOP_HEADERS)


# ============================================================
# WebSocket bridge
# ============================================================

async def pump_websocket(
    source,
    destination,
    direction,
    ws_id,
    stats,
):
    try:
        async for msg in source:

            if msg.type == WSMsgType.TEXT:
                size = len(msg.data.encode("utf-8"))

                timeline_seq = (
                    stats["c2o_frames"] + 1
                    if direction == "CODEX -> OPENAI"
                    else stats["o2c_frames"] + 1
                )
                await append_raw_text_frame(ws_id, direction, timeline_seq, msg.data, size)

                if direction == "CODEX -> OPENAI":
                    stats["c2o_frames"] += 1
                    stats["c2o_bytes"] += size

                    seq = stats["c2o_frames"]
                    is_json, payload = parse_payload(msg.data)

                    suffix = "json" if is_json else "txt"
                    path = (
                        REQUEST_DIR
                        / f"ws_{ws_id:03d}_{seq:04d}_codex_to_openai.{suffix}"
                    )

                    if is_json:
                        write_json(path, payload)
                    else:
                        path.write_text(payload, encoding="utf-8")

                    if PRINT_CODEX_CONTENT:
                        print_frame_content(ws_id, direction, msg.data, size)
                    colored_print(GREEN, f"[WS-{ws_id:03d}] C->O {size} bytes saved: {path.relative_to(LOG_DIR)}")

                else:
                    stats["o2c_frames"] += 1
                    stats["o2c_bytes"] += size

                    if SAVE_OPENAI_RESPONSES:
                        is_json, payload = parse_payload(msg.data)
                        seq = stats["o2c_frames"]
                        suffix = "json" if is_json else "txt"
                        response_path = RESPONSE_DIR / f"ws_{ws_id:03d}_{seq:04d}_openai_to_codex.{suffix}"
                        if is_json:
                            write_json(response_path, payload)
                        else:
                            response_path.write_text(payload, encoding="utf-8")

                    assemble_openai_response(ws_id, msg.data)

                    if PRINT_OPENAI_CONTENT:
                        print_frame_content(ws_id, direction, msg.data, size)
                    colored_print(CYAN, f"[WS-{ws_id:03d}] O->C {size} bytes")

                await destination.send_str(msg.data)

            elif msg.type == WSMsgType.BINARY:
                size = len(msg.data)

                if direction == "CODEX -> OPENAI":
                    stats["c2o_binary_frames"] += 1
                    stats["c2o_bytes"] += size
                else:
                    stats["o2c_binary_frames"] += 1
                    stats["o2c_bytes"] += size

                event(
                    f"WS-{ws_id:03d} {direction} BINARY {size} bytes"
                )

                await destination.send_bytes(msg.data)

            elif msg.type == WSMsgType.CLOSE:
                event(f"WS-{ws_id:03d} {direction} CLOSE")
                break

            elif msg.type == WSMsgType.CLOSED:
                event(f"WS-{ws_id:03d} {direction} CLOSED")
                break

            elif msg.type == WSMsgType.ERROR:
                event(
                    f"WS-{ws_id:03d} {direction} ERROR: "
                    f"{error_summary(source.exception())}"
                )
                break

    except asyncio.CancelledError:
        raise

    except Exception as exc:
        event(
            f"WS-{ws_id:03d} {direction} PUMP ERROR: "
            f"{error_summary(exc)}"
        )


async def websocket_proxy(request):
    ws_id = next(WS_COUNTER)
    path = request.rel_url.raw_path_qs
    upstream_url = UPSTREAM_WS.rstrip("/") + path

    meta = {
        "ws_id": ws_id,
        "started_at": now_text(),
        "path": path,
        "upstream": upstream_url,
        "network_proxy": proxy_display(),
        "user_agent": request.headers.get("user-agent"),
        "originator": request.headers.get("originator"),
        "subagent": request.headers.get("x-openai-subagent"),
    }

    write_json(
        META_DIR / f"ws_{ws_id:03d}.json",
        meta,
    )

    event(
        f"WS-{ws_id:03d} CONNECT "
        f"path={path}"
        + (
            f" subagent={meta['subagent']}"
            if meta["subagent"]
            else ""
        )
    )

    headers = make_upstream_headers(request)

    protocol_header = request.headers.get(
        "Sec-WebSocket-Protocol",
        ""
    )

    protocols = tuple(
        item.strip()
        for item in protocol_header.split(",")
        if item.strip()
    )

    session = request.app[SESSION_KEY]

    try:
        upstream_ws = await session.ws_connect(
            upstream_url,
            headers=headers,
            protocols=protocols,
            proxy=NETWORK_PROXY,
            compress=15,
            max_msg_size=0,
            autoping=True,
            autoclose=True,
        )

    except Exception as exc:
        event(
            f"WS-{ws_id:03d} UPSTREAM CONNECT ERROR: "
            f"{error_summary(exc)}"
        )

        status = exc.status if isinstance(exc, WSServerHandshakeError) else 502
        return web.Response(
            status=status if 400 <= status <= 599 else 502,
            text=(
                "Failed to connect upstream WebSocket.\n"
                f"{error_summary(exc)}\n"
            ),
        )

    downstream_protocols = (
        (upstream_ws.protocol,)
        if upstream_ws.protocol
        else ()
    )

    downstream_ws = web.WebSocketResponse(
        protocols=downstream_protocols,
        compress=True,
        max_msg_size=0,
        autoping=True,
        autoclose=True,
    )

    try:
        await downstream_ws.prepare(request)

    except Exception as exc:
        event(
            f"WS-{ws_id:03d} DOWNSTREAM HANDSHAKE ERROR: {error_summary(exc)}"
        )
        await upstream_ws.close()
        raise

    event(f"WS-{ws_id:03d} BRIDGE OPEN")

    stats = {
        "c2o_frames": 0,
        "c2o_binary_frames": 0,
        "c2o_bytes": 0,
        "o2c_frames": 0,
        "o2c_binary_frames": 0,
        "o2c_bytes": 0,
    }

    codex_to_openai = asyncio.create_task(
        pump_websocket(
            downstream_ws,
            upstream_ws,
            "CODEX -> OPENAI",
            ws_id,
            stats,
        )
    )

    openai_to_codex = asyncio.create_task(
        pump_websocket(
            upstream_ws,
            downstream_ws,
            "OPENAI -> CODEX",
            ws_id,
            stats,
        )
    )

    try:
        done, pending = await asyncio.wait(
            {
                codex_to_openai,
                openai_to_codex,
            },
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in done:
            try:
                task.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                event(
                    f"WS-{ws_id:03d} BRIDGE TASK ERROR: {error_summary(exc)}"
                )

        for task in pending:
            task.cancel()

        await asyncio.gather(
            *pending,
            return_exceptions=True,
        )

    finally:
        if not downstream_ws.closed:
            await downstream_ws.close()

        if not upstream_ws.closed:
            await upstream_ws.close()

        summary = {
            **meta,
            "ended_at": now_text(),
            **stats,
        }

        write_json(
            META_DIR / f"ws_{ws_id:03d}_summary.json",
            summary,
        )

        ACTIVE_RESPONSE_IDS.pop(ws_id, None)
        for key in [k for k in ASSEMBLED if k[0] == ws_id]:
            ASSEMBLED.pop(key, None)
        for key in [k for k in ITEM_RESPONSE_IDS if k[0] == ws_id]:
            ITEM_RESPONSE_IDS.pop(key, None)

        event(
            f"WS-{ws_id:03d} BRIDGE CLOSED | "
            f"C->O {stats['c2o_frames']} text frames, "
            f"{stats['c2o_bytes']} bytes | "
            f"O->C {stats['o2c_frames']} text frames, "
            f"{stats['o2c_bytes']} bytes"
        )

    return downstream_ws


# ============================================================
# Ordinary HTTP forwarding
# ============================================================

async def http_proxy(request):
    path = request.rel_url.raw_path_qs
    upstream_url = UPSTREAM_HTTP.rstrip("/") + path

    event(f"HTTP {request.method} {path}")

    try:
        body = await request.read()
        session = request.app[SESSION_KEY]

        async with session.request(
            method=request.method,
            url=upstream_url,
            headers=make_upstream_headers(request),
            data=body,
            proxy=NETWORK_PROXY,
            allow_redirects=False,
        ) as upstream:

            response_headers = strip_hop_headers(upstream.headers, {
                "connection", "content-length", "transfer-encoding", "keep-alive",
                "proxy-authenticate", "proxy-authorization", "upgrade", "te", "trailer",
            })

            response = web.StreamResponse(
                status=upstream.status,
                reason=upstream.reason,
                headers=response_headers,
            )

            await response.prepare(request)

            async for chunk in upstream.content.iter_any():
                if chunk:
                    await response.write(chunk)

            await response.write_eof()

            event(
                f"HTTP {request.method} {path} -> {upstream.status}"
            )

            return response

    except Exception as exc:
        event(
            f"HTTP {request.method} {path} ERROR: "
            f"{error_summary(exc)}"
        )

        return web.Response(
            status=502,
            text=(
                "HTTP proxy error.\n"
                f"{error_summary(exc)}\n"
            ),
        )


# ============================================================
# App setup
# ============================================================

async def handler(request):
    upgrade = request.headers.get("Upgrade", "")

    if upgrade.lower() == "websocket":
        return await websocket_proxy(request)

    return await http_proxy(request)


async def create_session(app):
    timeout = ClientTimeout(
        total=None,
        connect=30,
        sock_connect=30,
        sock_read=None,
    )

    app[SESSION_KEY] = ClientSession(
        timeout=timeout,
        auto_decompress=False,
    )

    yield

    await app[SESSION_KEY].close()


def create_app():
    for folder in (LOG_DIR, REQUEST_DIR, RESPONSE_DIR, READABLE_DIR, META_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    app = web.Application(client_max_size=1024 ** 3)
    app.cleanup_ctx.append(create_session)
    app.router.add_route("*", "/{path:.*}", handler)
    return app


def main():
    print("===================================================")
    print("Codex WebSocket complete logger V4")
    print(f"Listen : http://{LISTEN_HOST}:{LISTEN_PORT}")
    print(f"Target : {UPSTREAM_HTTP}")
    print(f"Proxy  : {proxy_display() or 'direct'}")
    print(f"Logs   : {LOG_DIR}")
    print("Console: console.html + console_ansi.log")
    print("Raw responses: responses_raw/")
    print("Readable responses: responses_readable/")
    print("Complete WS TEXT timeline: websocket_text_raw.jsonl")
    print("Raw captures are NOT redacted. Review before sharing.")
    print("===================================================")
    web.run_app(create_app(), host=LISTEN_HOST, port=LISTEN_PORT, access_log=None)


if __name__ == "__main__":
    main()
