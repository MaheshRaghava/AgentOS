"""
base.py: BaseAgent with the google-genai SDK and a model fallback chain.

  1. Today's date is added to every prompt.
  2. A model that just failed is skipped for a short time (cooldown).
  3. Each call can set its own timeout. Long answers need more than 15 seconds.
"""
import asyncio
import time
from datetime import datetime, timezone

from google import genai
from google.genai import errors, types

from config import settings

DEFAULT_TIMEOUT = 15.0

# model name -> time (from time.monotonic) when we may try it again
_cooldown_until: dict[str, float] = {}

QUOTA_COOLDOWN = 300       # 429: quota is probably used up, skip for 5 minutes
NOT_FOUND_COOLDOWN = 3600  # 404: model name is wrong, skip for 1 hour
ERROR_COOLDOWN = 60        # 503, 504, timeout: skip for 1 minute

_COOLDOWN_BY_CODE = {
    429: QUOTA_COOLDOWN,
    404: NOT_FOUND_COOLDOWN,
    500: ERROR_COOLDOWN,
    503: ERROR_COOLDOWN,
    504: ERROR_COOLDOWN,
}


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%A, %B %d, %Y")


def _available_models() -> list[str]:
    """Models that are not in cooldown. If all are, try the full chain."""
    now = time.monotonic()
    models = [
        m for m in settings.gemini_model_chain
        if _cooldown_until.get(m, 0) <= now
    ]
    return models or list(settings.gemini_model_chain)


def _start_cooldown(model_name: str, seconds: int) -> None:
    _cooldown_until[model_name] = time.monotonic() + seconds


class BaseAgent:
    """
    Base class for all AgentOS workers.
    Use:  text = await self.generate_with_fallback(prompt)
    Long answers:  await self.generate_with_fallback(prompt, timeout=60)
    """

    def __init__(self):
        self.client = genai.Client(api_key=settings.gemini_api_key)

    async def generate_with_fallback(
        self, prompt: str, timeout: float = DEFAULT_TIMEOUT
    ) -> str:
        full_prompt = f"Today's date is {_today()} (UTC).\n\n{prompt}"
        first_model = settings.gemini_model_chain[0]
        http_ms = int(max(timeout - 5, 5) * 1000)  # SDK timeout, in milliseconds
        last_error = None
        loop = asyncio.get_event_loop()

        for model_name in _available_models():
            try:
                response = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda m=model_name: self.client.models.generate_content(
                            model=m,
                            contents=full_prompt,
                            config=types.GenerateContentConfig(
                                http_options=types.HttpOptions(timeout=http_ms)
                            ),
                        ),
                    ),
                    timeout=timeout,
                )

                text = (response.text or "").strip()
                if not text:
                    print(f"[BaseAgent] ⚠️ {model_name} returned empty text → trying next model")
                    last_error = Exception(f"{model_name} returned empty text")
                    continue

                _cooldown_until.pop(model_name, None)  # it works, so clear cooldown
                if model_name != first_model:
                    print(f"[BaseAgent] ✅ Recovered using fallback model: {model_name}")
                return text

            except asyncio.TimeoutError:
                print(f"[BaseAgent] ⏱️ {model_name} timed out after {timeout:.0f}s → trying next model")
                # A slow long answer is not a broken model, so only short calls start a cooldown
                if timeout <= DEFAULT_TIMEOUT:
                    _start_cooldown(model_name, ERROR_COOLDOWN)
                last_error = Exception(f"{model_name} timed out")
                continue

            except errors.APIError as exc:
                if exc.code in _COOLDOWN_BY_CODE:
                    print(f"[BaseAgent] ⚠️ {model_name} error (code {exc.code}) → trying next model")
                    _start_cooldown(model_name, _COOLDOWN_BY_CODE[exc.code])
                    last_error = exc
                    continue
                print(f"[BaseAgent] ❌ Critical API error in {model_name}: {exc}")
                raise

            except Exception as exc:
                msg = str(exc).lower()
                if any(w in msg for w in ("timed out", "deadline", "timeout", "read operation", "connection")):
                    print(f"[BaseAgent] ⏱️ {model_name} network problem → trying next model")
                    if timeout <= DEFAULT_TIMEOUT:
                        _start_cooldown(model_name, ERROR_COOLDOWN)
                    last_error = exc
                    continue
                print(f"[BaseAgent] ❌ Unexpected error in {model_name}: {exc}")
                raise

        raise RuntimeError(
            f"All Gemini models failed. Last error: {last_error}"
        )