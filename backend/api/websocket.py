"""
WebSocket endpoint — streams task events to the React dashboard in real time.
"""
import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from graph.redis_store import store

ws_router = APIRouter()


def _status_text(run) -> str:
    """Run status as a plain lowercase string (RunStatus is a str Enum)."""
    return str(getattr(run.status, "value", run.status)).lower()


def _is_settled(run) -> bool:
    """
    True when nothing more will ever be sent for this run.

    The graph saves final_output and publishes its events BEFORE the
    dispatcher flips the status to 'completed'. So a run whose final_output
    is already saved is finished, even if the status still says 'running'.
    A failed run is finished too.
    """
    return _status_text(run) == "failed" or bool(run.final_output)


def _build_state(run_id: str, run) -> dict:
    status = run.status
    if run.final_output and _status_text(run) != "failed":
        status = "completed"   # answer is saved, status flip is just a moment behind

    data = {
        "status": status,
        "goal": run.goal,
        "tasks": [
            {
                "id":           t.id,
                "name":         t.name,
                "worker":       t.worker,
                "status":       t.status,
                "description":  t.description,
                "dependencies": t.dependencies,
                # So a late-joining client still sees results and errors
                "output":       (t.output or "")[:500] or None,
                "error":        t.error,
            }
            for t in run.tasks
        ],
    }

    # Fast run: it finished before the client connected, so the final
    # answer goes inside this first message.
    if run.final_output:
        data["final_output"] = run.final_output

    return {"event": "run_state", "run_id": run_id, "data": data}


@ws_router.websocket("/ws/{run_id}")
async def websocket_run(websocket: WebSocket, run_id: str):
    """
    Client connects here after POST /goal returns a run_id.

    Order matters:
      1. Subscribe to the Redis channel FIRST.
      2. Then send the current state of the run.
    Any event published while we read the state waits in the subscription,
    so it is sent after the state and is not lost.

    If the run is already finished when we read it, the first message
    carries the final answer and we close right after.
    """
    await websocket.accept()
    print(f"[WS] Client connected for run: {run_id}")

    channel = f"run:{run_id}:pubsub"
    pubsub = None

    try:
        # Step 1 — subscribe first
        pubsub = store.pubsub()
        await pubsub.subscribe(channel)

        # Step 2 — send the current state so the UI is not blank
        try:
            run = await store.get_run(run_id)
            if run:
                await websocket.send_json(_build_state(run_id, run))

                if _is_settled(run):
                    print(f"[WS] Run already finished, closing: {run_id}")
                    await websocket.close()
                    return
        except WebSocketDisconnect:
            raise
        except Exception as e:
            print(f"[WS] Error sending initial state: {e}")

        # Step 3 — forward live events
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=0.1,
            )

            if message and message.get("type") == "message":
                try:
                    event = json.loads(message["data"])
                    await websocket.send_json(event)

                    # Run is over: stop after sending the last event
                    if event.get("event") in ("run_completed", "run_failed"):
                        break

                except Exception as e:
                    print(f"[WS] Error forwarding event: {e}")

            # Check if the client disconnected
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=0.01)
            except asyncio.TimeoutError:
                pass  # Normal: the client is just listening
            except WebSocketDisconnect:
                print(f"[WS] Client disconnected: {run_id}")
                break

            await asyncio.sleep(0.05)

    except WebSocketDisconnect:
        print(f"[WS] Client disconnected: {run_id}")
    except Exception as e:
        print(f"[WS] Error: {e}")
    finally:
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(channel)
                closer = getattr(pubsub, "aclose", None) or pubsub.close
                await closer()
            except Exception:
                pass
        print(f"[WS] Closed connection: {run_id}")