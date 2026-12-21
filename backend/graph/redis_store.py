import json
from typing import Optional

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from config import settings
from graph.models import Run, Task


class RedisStore:
    """
    Key schema:
        run:{run_id}           →  Run JSON (no tasks)
        run:{run_id}:tasks     →  Hash { task_id: Task JSON }
        run:{run_id}:pubsub    →  pub/sub channel
    """

    def __init__(self):
        self._client: Optional[aioredis.Redis] = None

    async def connect(self):
        # Already connected: do nothing (routes.py calls this on every goal)
        if self._client is not None:
            return

        client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=30,           # wait up to 30s for a reply
            socket_connect_timeout=10,   # wait up to 10s to connect
            socket_keepalive=True,       # keep idle connections alive
            health_check_interval=30,    # check the connection every 30s
            retry=Retry(ExponentialBackoff(cap=3, base=0.3), 4),
            retry_on_error=[RedisConnectionError, RedisTimeoutError],
        )
        try:
            await client.ping()
        except Exception:
            await client.aclose()
            raise

        self._client = client
        print("[Redis] Connected ✓")

    async def disconnect(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> aioredis.Redis:
        if not self._client:
            raise RuntimeError("Call await store.connect() first")
        return self._client

    # --- Run helpers ---------------------------------------------------

    async def save_run(self, run: Run) -> None:
        payload = run.model_dump_json(exclude={"tasks"})
        await self.client.set(f"run:{run.id}", payload, ex=86400)

    async def get_run(self, run_id: str) -> Optional[Run]:
        raw = await self.client.get(f"run:{run_id}")
        if not raw:
            return None
        data = json.loads(raw)
        data["tasks"] = await self._load_tasks(run_id)
        return Run(**data)

    async def update_run_status(self, run_id: str, status: str) -> None:
        raw = await self.client.get(f"run:{run_id}")
        if raw:
            data = json.loads(raw)
            data["status"] = status
            await self.client.set(f"run:{run_id}", json.dumps(data), ex=86400)

    async def set_final_output(self, run_id: str, output: str) -> None:
        raw = await self.client.get(f"run:{run_id}")
        if raw:
            data = json.loads(raw)
            data["final_output"] = output
            await self.client.set(f"run:{run_id}", json.dumps(data), ex=86400)

    # --- Task helpers --------------------------------------------------

    async def save_task(self, run_id: str, task: Task) -> None:
        await self.client.hset(
            f"run:{run_id}:tasks",
            task.id,
            task.model_dump_json(),
        )
        await self.client.expire(f"run:{run_id}:tasks", 86400)

    async def get_task(self, run_id: str, task_id: str) -> Optional[Task]:
        raw = await self.client.hget(f"run:{run_id}:tasks", task_id)
        return Task(**json.loads(raw)) if raw else None

    async def get_all_tasks(self, run_id: str) -> list[Task]:
        raw_map = await self.client.hgetall(f"run:{run_id}:tasks")
        return [Task(**json.loads(v)) for v in raw_map.values()]

    async def _load_tasks(self, run_id: str) -> list[dict]:
        raw_map = await self.client.hgetall(f"run:{run_id}:tasks")
        return [json.loads(v) for v in raw_map.values()]

    # --- Pub/Sub -------------------------------------------------------

    async def publish(self, run_id: str, event: dict) -> None:
        # A missed live update must never stop a run, so errors are only printed
        try:
            await self.client.publish(f"run:{run_id}:pubsub", json.dumps(event))
        except Exception as e:
            print(f"[Redis] publish skipped: {e}")

    def pubsub(self):
        return self.client.pubsub()


store = RedisStore()