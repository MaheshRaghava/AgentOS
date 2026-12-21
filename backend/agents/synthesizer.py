"""
synthesizer.py — Final synthesis agent with source attribution.

Flow:
  - Code and its printed result are taken OUT of the text before the model
    sees it, and replaced by a placeholder like [[CODE_RESULT_1]].
  - The model writes the answer around the placeholders.
  - Our code puts the REAL code and the REAL printed result back.
    This way the model can never rewrite them.
  - A "Review note" from the coder is kept apart and shown ONCE by our code,
    so the model cannot repeat it.
  - Source links are collected from the researcher outputs.
"""
import re

from graph.models import Task
from db.mongo import mongo_db
from agents.base import BaseAgent

# Matches the text the coder agent returns:
#   Code:\n```python\n...\n```\n\nOutput:\n...
# or, when it failed:
#   Code (with errors after N attempts):\n```python\n...\n```\n\nLast error:\n...
# A result ends at the next "[task_name]" header or at the end of the text.
_CODER_BLOCK = re.compile(
    r"Code(?: \(with errors after \d+ attempts\))?:\n```python\n(?P<code>.*?)\n```\n\n"
    r"(?P<label>Output|Last error):\n(?P<result>.*?)"
    r"(?=\n\n\[[A-Za-z_][A-Za-z0-9_\-]*\]\n|\Z)",
    re.DOTALL,
)

_REVIEW_NOTE_SPLIT = "\n\nReview note:"

SYNTHESIZER_PROMPT = """You are a result aggregator. Your job is to combine outputs from several research tasks into one structured final answer.

ORIGINAL GOAL: {goal}

TASK OUTPUTS:
{outputs}

SOURCES COLLECTED:
{sources}

RULES:
- Only use information from the task outputs above.
- Do NOT add new ideas, advice, or explanations that are not in the outputs.
- Do NOT fill gaps with general knowledge. If something was not found, write: "The research did not find this."
- Never mention "agents", "the provided documentation", or how the research was done.
- If task outputs give different values for the same fact (for example two version numbers), say that they differ and show each one. Do not pick one silently.
- Where code and its result belong, write the placeholder (for example [[CODE_RESULT_1]]) on its own line, exactly as given. Do not write any code or program output yourself. The placeholder is replaced by the real code and real result afterwards.
- The "Printed result" under a placeholder is for you to read. Use it for your explanation and recommendation, but do not copy it.
- A "Review note" under a placeholder is shown automatically after the code. Do not repeat it or write your own note about it. If it says the result is unreliable, do not use that result as evidence.
- If the printed result shows that something could not be measured (for example it could not connect), say so in one plain sentence and say the script must be run where those services are running. Never present a missing or 0 value as a real measurement.
- If a printed result looks wrong or the numbers do not add up, say so clearly. Do not silently correct it.
- When the goal asks for a recommendation, give the reason, name one trade-off, and use the printed result as evidence when it is available. Do not recommend something that goes against the goal.
- Preserve factual content and numbers exactly as given.
- Combine and deduplicate overlapping information.
- Structure the answer clearly with headings and bullet points where appropriate.
- End with a consolidated **Sources** section containing ALL the URLs provided.

Format in clean markdown.
"""

SIMPLE_SYNTHESIZER_PROMPT = """You are a result aggregator. Structure the following research output into a clean, readable answer.

GOAL: {goal}

RESEARCH OUTPUT:
{outputs}

RULES:
- Only use information from the research output above.
- Do NOT add new ideas or fill gaps with general knowledge. If something was not found, write: "The research did not find this."
- Never mention "agents", "the provided documentation", or how the research was done.
- Where code and its result belong, write the placeholder (for example [[CODE_RESULT_1]]) on its own line, exactly as given. Do not write any code or program output yourself.
- A "Review note" under a placeholder is shown automatically after the code. Do not repeat it.
- If the printed result shows that something could not be measured, say so in one plain sentence. Never present a missing or 0 value as a real measurement.
- Preserve all facts and numbers exactly.
- Format clearly in markdown.
- Include any sources mentioned in the research.
"""


def _fill(template: str, values: dict) -> str:
    """Fill {goal}, {outputs}, {sources} in ONE pass, so inserted text is never scanned again."""
    return re.sub(
        r"\{(goal|outputs|sources)\}",
        lambda m: values.get(m.group(1), ""),
        template,
    )


class SynthesizerAgent(BaseAgent):

    async def run(self, task: Task, run_id: str = "", goal: str = "") -> str:
        print("[Synthesizer] Starting synthesis...")

        # Sources come from the text WITHOUT code blocks (code can contain URLs)
        sources = self._extract_sources(_CODER_BLOCK.sub("", task.description))
        print(f"[Synthesizer] Found {len(sources)} sources")

        # Take the code out and leave placeholders for the model
        marked_text, code_blocks = self._mark_code_blocks(task.description)
        if code_blocks:
            print(f"[Synthesizer] Protected {len(code_blocks)} code block(s) from rewriting")

        actual_goal = goal or task.description[:200]

        if sources:
            prompt = _fill(SYNTHESIZER_PROMPT, {
                "goal": actual_goal,
                "outputs": marked_text,
                "sources": "\n".join(f"- {s}" for s in sources),
            })
        else:
            prompt = _fill(SIMPLE_SYNTHESIZER_PROMPT, {
                "goal": actual_goal,
                "outputs": marked_text,
            })

        output = await self.generate_with_fallback(prompt, timeout=60)

        # Put the REAL code and REAL printed result back
        output = self._put_code_back(output, code_blocks)

        # If sources exist but the model did not include them, add them
        if sources and "sources" not in output.lower():
            output += "\n\n---\n## Sources\n" + "\n".join(f"- {s}" for s in sources)
            print(f"[Synthesizer] Appended {len(sources)} sources manually")

        print(f"[Synthesizer] Done — {len(output)} chars, {len(sources)} sources")

        # Save to MongoDB
        if run_id:
            try:
                await mongo_db.save_run_output(run_id, goal, output)
            except Exception as e:
                print(f"[Synthesizer] MongoDB save skipped: {e}")

        return output

    # ------------------------------------------------------------------
    # Code protection
    # ------------------------------------------------------------------

    def _mark_code_blocks(self, text: str) -> tuple[str, list[dict]]:
        """Replace each coder block with a placeholder. Returns (new text, blocks)."""
        blocks: list[dict] = []

        def repl(m: re.Match) -> str:
            result = m.group("result").strip()
            note = ""

            # Keep the coder's review note apart from the printed result
            if _REVIEW_NOTE_SPLIT in result:
                result, note = result.split(_REVIEW_NOTE_SPLIT, 1)
                result, note = result.strip(), note.strip()

            blocks.append({
                "code": m.group("code"),
                "label": m.group("label"),
                "result": result,
                "note": note,
            })
            token = f"[[CODE_RESULT_{len(blocks)}]]"

            marked = (
                f"{token}\n"
                f"(The program's printed result is shown below so you can read it. "
                f"Do not copy it. {token} is replaced by the real code and result.)\n"
                f"Printed result:\n{result}\n"
            )
            if note:
                marked += (
                    f"Review note (shown automatically after the code, do not repeat it): "
                    f"{note}\n"
                )
            return marked

        return _CODER_BLOCK.sub(repl, text), blocks

    def _render_block(self, block: dict) -> str:
        label = "Output" if block["label"] == "Output" else "Last error (the code did not run successfully)"
        rendered = (
            f"```python\n{block['code']}\n```\n\n"
            f"**{label}:**\n```text\n{block['result']}\n```"
        )
        if block.get("note"):
            rendered += f"\n\n**Review note:** {block['note']}"
        return rendered

    def _put_code_back(self, output: str, blocks: list[dict]) -> str:
        """Replace placeholders with the real code. Add any block the model forgot."""
        missing = []
        for i, block in enumerate(blocks, 1):
            token = f"[[CODE_RESULT_{i}]]"
            rendered = self._render_block(block)
            if token in output:
                output = output.replace(token, rendered)
            else:
                missing.append(rendered)

        if not missing:
            return output

        extra = "\n\n## Code and Result\n\n" + "\n\n".join(missing) + "\n\n"

        # Put it before the Sources section if there is one
        matches = list(re.finditer(r"\n(?:#{1,6}\s*)?\*{0,2}Sources\*{0,2}:?[ \t]*\n", output))
        if matches:
            pos = matches[-1].start()
            return output[:pos] + extra + output[pos:]
        return output + extra

    # ------------------------------------------------------------------
    # Sources
    # ------------------------------------------------------------------

    def _extract_sources(self, text: str) -> list[str]:
        """
        Extract source links from the researcher outputs.
        Markdown links come first (they have titles), then bare URLs.
        Each page is listed only once, even if it appears in both forms.
        """
        sources = []
        seen = set()

        def clean(url: str) -> str:
            return url.strip().rstrip(".,;:)]}'\"")

        # 1. Markdown links: [Title](URL)
        for title, url in re.findall(r'\[([^\]]+)\]\((https?://[^\s\)]+)\)', text):
            url = clean(url)
            key = url.rstrip("/")
            if key not in seen:
                seen.add(key)
                sources.append(f"[{title.strip()}]({url})")

        # 2. Bare URLs that are not already listed
        for url in re.findall(r'https?://[^\s\'"<>\)\]]+', text):
            url = clean(url)
            key = url.rstrip("/")
            if key not in seen:
                seen.add(key)
                sources.append(url)

        return sources[:15]


synthesizer_agent = SynthesizerAgent()

async def run_synthesizer(task: Task) -> str:
    return await synthesizer_agent.run(task)