"""
Coder agent — writes Python code, runs it, and fixes it when it fails.
Called by dispatcher when task.worker == WorkerType.CODER

Two checks:
  1. The code must run without an error (up to 3 attempts).
  2. A review step reads the printed result and looks for mistakes such as
     a value printed twice, a missing value, a fake 0 from a failed
     measurement, or numbers that do not add up.
     A crash is easy to see. A wrong result is not, so this step is needed.

This is basic safety, not a real sandbox. The code runs in a subprocess
with a timeout and a list of blocked words.
"""
from graph.models import Task
from tools.code_exec import execute_code
from agents.base import BaseAgent

CODER_PROMPT = """You are an expert Python programmer. Write clean, working Python code for the task below.

TASK: {description}

Rules:
- Output ONLY the Python code. No explanation, no markdown, no code fences.
- The code must be self-contained and runnable as a script.
- Do not use external libraries unless they are standard Python.
- NEVER use input() or any interactive prompts — the code runs non-interactively.
- Use the exact input data given in the task. If the task gives no data, use 2-3 hardcoded examples.
- Follow EVERY rule in the task exactly. This includes tie-break rules and what happens to stored data when an item is removed. If a rule needs extra data (for example a "last used" time that changes on every access), keep that data and update it.
- Print ONLY what the task asks for. Do not print a recommendation, summary, or advice unless the task asks for it.
- Use a separate variable for each value. Before you print, check that each label is printed with its own variable and no value is printed twice by mistake.
- NEVER hide a failure. Do not use a catch-all `except` that returns a default number such as 0. If a connection or a step fails, print one clear line that says what failed (for example "Redis: could not connect to 127.0.0.1:6379") and print no number for it.
- If the task asks for a benchmark or timing, do a short warm-up first, time each operation the task names separately (for example GET and SET), and print the average and the 95th percentile for each.
- The task may contain a part that starts with "--- NOTES FROM EARLIER TASKS". Use it only as background. The part before it is what you must do.
"""

FIX_PROMPT = """The Python code you wrote needs a fix.

TASK: {description}

PREVIOUS CODE:
{code}

PROBLEM:
{error}

Rules:
- Output ONLY the fixed Python code. No explanation, no markdown fences.
- NEVER use input() — the code runs non-interactively. Use hardcoded values instead.
- Follow EVERY rule in the task exactly (tie-breaks, ordering, what happens when an item is removed).
- Print ONLY what the task asks for.
- NEVER hide a failure. Do not return a default number such as 0 when something fails. Print one clear line that says what failed.
- Keep the parts of the code that already work.
"""

REVIEW_PROMPT = """You are checking the result of a Python program.

TASK: {description}

CODE:
{code}

PRINTED OUTPUT:
{output}

Check only these things:
1. Does the output show every value the task asked to print?
2. Is each printed label shown with its own value (no value printed twice by mistake)?
3. Do the numbers add up when the task gives enough facts to check them (for example: hits + misses = number of requests)?
4. Does the code follow every rule in the task (tie-breaks, ordering, what happens when an item is removed)?
5. Is any measured value exactly 0, empty, or missing where a real number is expected? That means the measurement failed. It is a PROBLEM, unless the output clearly says what could not be measured.

A clear message that a service could not be reached is acceptable. It is NOT a problem.
Describe only what you can see in the output. Do not guess the cause.

Reply with exactly "OK" if everything is correct.
Otherwise reply with "PROBLEM:" followed by one or two short sentences that say what is wrong.
"""

# Dangerous operations that should never be executed
DANGEROUS_KEYWORDS = [
    "os.remove", "os.unlink", "os.rmdir", "os.system",
    "shutil.rmtree", "shutil.move", "shutil.copy",
    "subprocess.run", "subprocess.call", "subprocess.Popen",
    "__import__", "eval(", "exec(",
    "open(", "glob.glob",
]

MAX_RETRIES = 3

_NOTES_MARKER = "--- NOTES FROM EARLIER TASKS"


class CoderAgent(BaseAgent):

    def __init__(self):
        super().__init__()  # BaseAgent handles model chain

    def _is_dangerous(self, code: str) -> str | None:
        """Returns the blocked keyword if the code is dangerous, else None."""
        for keyword in DANGEROUS_KEYWORDS:
            if keyword in code:
                return keyword
        return None

    def _task_only(self, description: str) -> str:
        """The task without the notes from earlier tasks."""
        return description.split(_NOTES_MARKER, 1)[0].strip()

    def _format_success(self, code: str, output: str) -> str:
        # The synthesizer reads this exact format, so do not change it
        return f"Code:\n```python\n{code}\n```\n\nOutput:\n{output}"

    async def run(self, task: Task) -> str:
        print(f"[Coder] Starting: {task.name}")

        code = await self._generate_code(task.description)

        # Safety check — block dangerous operations before execution
        danger = self._is_dangerous(code)
        if danger:
            print(f"[Coder] BLOCKED dangerous code — contains: {danger}")
            return f"⚠️ Security: This task would generate code containing `{danger}`, which is not allowed for safety reasons. Please provide a safer coding task."

        last_error = ""

        for attempt in range(MAX_RETRIES):
            print(f"[Coder] Executing code (attempt {attempt + 1}/{MAX_RETRIES})")
            result = await execute_code(code)

            if result["success"]:
                output = result["stdout"].strip() or "Code executed successfully (no output)."

                # The code ran. Now check that the result is correct.
                problem = await self._review(task.description, code, output)
                if problem is None:
                    print(f"[Coder] Success on attempt {attempt + 1}")
                    return self._format_success(code, output)

                print(f"[Coder] Review found a problem: {problem[:150]}")

                if attempt < MAX_RETRIES - 1:
                    code = await self._fix_code(
                        task.description, code,
                        f"The program ran, but its result is wrong. {problem}",
                    )
                    danger = self._is_dangerous(code)
                    if danger:
                        print(f"[Coder] BLOCKED dangerous code after fix — contains: {danger}")
                        return f"⚠️ Security: Cannot execute code containing `{danger}`."
                    continue

                # Last attempt: return the result, but say what the review found
                return self._format_success(code, output) + f"\n\nReview note: {problem}"

            last_error = result["stderr"] or result.get("error", "Unknown error")
            print(f"[Coder] Attempt {attempt + 1} failed: {last_error[:100]}")

            if attempt < MAX_RETRIES - 1:
                code = await self._fix_code(task.description, code, last_error)

                danger = self._is_dangerous(code)
                if danger:
                    print(f"[Coder] BLOCKED dangerous code after fix — contains: {danger}")
                    return f"⚠️ Security: Cannot execute code containing `{danger}`."

        # All retries used — return the code with the last error
        return f"Code (with errors after {MAX_RETRIES} attempts):\n```python\n{code}\n```\n\nLast error:\n{last_error}"

    async def _review(self, description: str, code: str, output: str) -> str | None:
        """
        Ask the model to check the printed result.
        Returns None if it looks correct, or a short problem text.
        If the review itself fails, it does not block the result.
        """
        try:
            prompt = REVIEW_PROMPT\
                .replace("{description}", self._task_only(description)[:3000])\
                .replace("{code}", code[:6000])\
                .replace("{output}", output[:3000])
            reply = (await self.generate_with_fallback(prompt)).strip()
        except Exception as e:
            print(f"[Coder] Review skipped: {e}")
            return None

        upper = reply.upper()
        if upper.startswith("OK"):
            return None
        if upper.startswith("PROBLEM"):
            return reply.split(":", 1)[-1].strip() or reply
        return None  # unclear reply: do not block the result

    async def _generate_code(self, description: str) -> str:
        prompt = CODER_PROMPT.replace("{description}", description)
        raw = await self.generate_with_fallback(prompt)
        return self._clean_code(raw)

    async def _fix_code(self, description: str, code: str, error: str) -> str:
        prompt = FIX_PROMPT\
            .replace("{description}", description)\
            .replace("{code}", code)\
            .replace("{error}", error)
        raw = await self.generate_with_fallback(prompt)
        return self._clean_code(raw)

    def _clean_code(self, raw: str) -> str:
        """Strip markdown fences if the model adds them."""
        import re
        cleaned = re.sub(r"```(?:python)?\s*", "", raw).replace("```", "").strip()
        return cleaned


coder_agent = CoderAgent()

async def run_coder(task: Task) -> str:
    return await coder_agent.run(task)