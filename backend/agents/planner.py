"""
planner.py: Smart planner with dynamic agent allocation.

Step 1: classify the goal as simple / moderate / complex.
Step 2: build the task graph with a prompt for that level.

Questions whose answer changes over time (people, rankings, prices, news)
are never answered from model memory. They always go to web search.

A browser task is only allowed when the task contains a real URL.

The task graph is checked before it is used:
  - at most MAX_TASKS tasks
  - unknown or self dependencies are removed
  - circular dependencies are broken (otherwise tasks would never run)
"""
import json
import re
from enum import Enum

from config import settings
from graph.models import Task, WorkerType
from agents.base import BaseAgent
from agents.freshness import needs_fresh_data


class ComplexityTier(str, Enum):
    SIMPLE   = "simple"
    MODERATE = "moderate"
    COMPLEX  = "complex"


# Most tasks one run may have (protects rate limits on the free tier)
MAX_TASKS = 7

# A goal may be answered directly only if it starts like a timeless question.
# "who is", "when is", "where is", "which is" are removed on purpose,
# because their answers often change.
DIRECT_ANSWER_PATTERNS = [
    "what is", "define", "explain", "what are",
    "how does", "why is", "why does", "what does",
]

# Words that mean the user wants work done (code, scripts), not a short answer
_TASK_PATTERN = re.compile(
    r"\b(?:write|code|function|script|program|implement|create|build|generate|make)\b"
)

# A real web address
_URL_PATTERN = re.compile(r"https?://\S+")


CLASSIFIER_PROMPT = """Classify this goal into exactly one complexity tier.

TIERS:
- simple   : Single factual question, definition, or explanation. One topic. No comparison needed.
- moderate : Comparison, multi-angle research, or explanation needing 2-3 perspectives.
- complex  : Multi-part research + analysis + code, or requires 4+ distinct research areas.

EXAMPLES:
"What is React?" → simple
"What is JWT authentication?" → simple
"Who is the richest person in the world?" → simple
"Compare React vs Vue vs Angular" → moderate
"Explain microservices architecture with pros and cons" → moderate
"Write a Python function to find prime numbers" → complex
"Write code that calculates fibonacci sequence" → complex
"Create a script to sort a list of numbers" → complex
"Research the top 5 AI frameworks, compare them, and write sample code" → complex
"Research quantum computing, explain concepts, and show Python simulation" → complex

GOAL: {goal}

Reply with ONLY one word: simple, moderate, or complex"""


MODERATE_PROMPT = """You are a task planning AI. This is a MODERATE goal — it needs one researcher task per item being compared.

RULES:
1. Return a JSON array with ONE researcher task per item/framework/technology being compared or researched.
2. Each task MUST have these exact fields: "name", "description", "worker", "dependencies"
3. Every task uses the "researcher" worker.
4. All tasks have empty dependencies (they run in parallel).
5. DO NOT add a summarizer or synthesizer task — that is handled automatically.
6. Research task descriptions must name the technical topic in plain words and must not contain the user's example numbers.

EXAMPLE FOR COMPARING 3 FRAMEWORKS:
[
  {
    "name": "research_react",
    "description": "Research React.js features, pros, and cons",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_vue",
    "description": "Research Vue.js features, pros, and cons",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_angular",
    "description": "Research Angular features, pros, and cons",
    "worker": "researcher",
    "dependencies": []
  }
]

GOAL: {goal}

Output ONLY the JSON array (no explanation, no markdown), nothing else:"""


COMPLEX_PROMPT = """You are a task planning AI. This is a COMPLEX goal — use the full pipeline.

RULES:
1. Return a JSON array with 3-7 tasks.
2. Each task MUST have these exact fields: "name", "description", "worker", "dependencies"
3. When the goal asks for "top N items" or "compare multiple items", create ONE researcher task for EACH item.
4. Researcher tasks that collect new information must have EMPTY dependencies (they run in parallel).
5. Only a task that builds on earlier findings (for example a final plan) may depend on them.
6. Use coder only if code execution is explicitly requested.
7. DO NOT create separate "test" or "verify" tasks — the coder checks its own output.
8. Max 7 tasks — stay focused.
9. Add a dependency ONLY when a task needs the actual output of another task.
10. A plan or recommendation task depends on the research tasks it uses, NOT on the coder task.
11. For a coder task, copy every output requirement and every rule from the goal word for word into its description (for example: the input data, tie-break rules, and what to print).
12. Research task descriptions must name the technical topic in plain words and must not contain the user's example numbers.
13. Use the "browser" worker ONLY when the goal contains a full URL that starts with http:// or https://, and put that URL inside the task description. If the goal only mentions "official documentation" of a product, use the "researcher" worker.
14. Do NOT create a task that only writes a recommendation or a summary. The final answer step writes it, using all the results.

AVAILABLE WORKERS:
- researcher  : searches the web and summarizes findings (use this for almost everything)
- coder       : writes and runs Python code (only for actual coding tasks)
- browser     : reads ONE specific web page, only when a full URL is given in the goal

EXAMPLE FOR "top 5 vector databases with code":
[
  {
    "name": "research_pinecone",
    "description": "Research Pinecone features, pricing, performance, and scalability",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_qdrant",
    "description": "Research Qdrant features, pricing, performance, and scalability",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_milvus",
    "description": "Research Milvus features, pricing, performance, and scalability",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_weaviate",
    "description": "Research Weaviate features, pricing, performance, and scalability",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_chroma",
    "description": "Research Chroma features, pricing, performance, and scalability",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "write_pinecone_code",
    "description": "Write Python script to connect to Pinecone and perform similarity search",
    "worker": "coder",
    "dependencies": ["research_pinecone", "research_qdrant", "research_milvus", "research_weaviate", "research_chroma"]
  }
]

EXAMPLE FOR COMPLEX GOAL (general):
[
  {
    "name": "research_frameworks",
    "description": "Research the top 3 JavaScript frameworks",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "research_performance",
    "description": "Research performance benchmarks for JavaScript frameworks",
    "worker": "researcher",
    "dependencies": []
  },
  {
    "name": "write_sample_code",
    "description": "Write a simple React component example",
    "worker": "coder",
    "dependencies": ["research_frameworks"]
  }
]

GOAL: {goal}

Output ONLY the JSON array (no explanation, no markdown), nothing else:"""


class PlannerAgent(BaseAgent):

    def __init__(self):
        super().__init__()

    async def plan(self, goal: str) -> list[Task]:
        # Step 1: classify
        tier = await self._classify(goal)
        print(f"[Planner] Goal complexity: {tier.value.upper()} — '{goal[:60]}'")

        # Step 2: direct answer only for timeless questions
        if self._should_answer_directly(goal, tier):
            print("[Planner] Using DIRECT ANSWER (no web search)")
            return [Task(
                name="direct_answer",
                description=goal,
                worker=WorkerType.SUMMARIZER,
                dependencies=[],
            )]

        # Step 3: build tasks for this level
        task_dicts = await self._generate_tasks(goal, tier)

        if not task_dicts:
            print("[Planner] WARNING: Fallback to single researcher task")
            task_dicts = [{
                "name": "research_goal",
                "description": goal,
                "worker": "researcher",
                "dependencies": [],
            }]

        tasks = self._build_tasks(task_dicts)

        print(f"[Planner] Allocated {len(tasks)} worker(s) [{tier.value}]:")
        for t in tasks:
            deps = [d[:6] for d in t.dependencies]
            print(f"  [{t.worker.value}] {t.name}  deps={deps}")

        return tasks

    # ------------------------------------------------------------------
    # Direct answer check
    # ------------------------------------------------------------------

    def _should_answer_directly(self, goal: str, tier: ComplexityTier) -> bool:
        """
        True only for timeless questions like "What is a REST API?".
        Anything that can change over time goes to web search.
        """
        if tier != ComplexityTier.SIMPLE:
            return False

        goal_lower = goal.lower().strip().rstrip("?.").strip()

        if not any(goal_lower.startswith(p) for p in DIRECT_ANSWER_PATTERNS):
            return False

        if len(goal.split()) > 20:
            return False

        if needs_fresh_data(goal_lower):
            print("[Planner] Direct answer rejected: the answer can change over time → web search")
            return False

        if _TASK_PATTERN.search(goal_lower):
            print("[Planner] Direct answer rejected: this is a task, not a question")
            return False

        return True

    # ------------------------------------------------------------------
    # Step 1: complexity classifier
    # ------------------------------------------------------------------

    async def _classify(self, goal: str) -> ComplexityTier:
        prompt = CLASSIFIER_PROMPT.replace("{goal}", goal)
        try:
            raw = await self.generate_with_fallback(prompt)
            tier_str = raw.strip().lower()
            if "complex" in tier_str:
                return ComplexityTier.COMPLEX
            if "moderate" in tier_str:
                return ComplexityTier.MODERATE
            return ComplexityTier.SIMPLE
        except Exception as e:
            print(f"[Planner] Classifier error: {e} — defaulting to MODERATE")
            return ComplexityTier.MODERATE

    # ------------------------------------------------------------------
    # Step 2: task generation per level
    # ------------------------------------------------------------------

    async def _generate_tasks(self, goal: str, tier: ComplexityTier) -> list[dict]:
        if tier == ComplexityTier.SIMPLE:
            return [{
                "name": "research_and_answer",
                "description": f"Research and provide a complete, detailed answer to: {goal}",
                "worker": "researcher",
                "dependencies": [],
            }]

        prompt_template = (
            MODERATE_PROMPT if tier == ComplexityTier.MODERATE else COMPLEX_PROMPT
        )
        prompt = prompt_template.replace("{goal}", goal)

        try:
            raw = await self.generate_with_fallback(prompt)
            print(f"[Planner] Raw response ({tier.value}):\n{raw[:400]}\n")
            return self._parse_json_robust(raw)
        except Exception as e:
            print(f"[Planner] Task generation error: {e}")
            return []

    # ------------------------------------------------------------------
    # JSON parsing
    # ------------------------------------------------------------------

    def _parse_json_robust(self, raw: str) -> list[dict]:
        for match in re.findall(r"```(?:json)?\s*([\s\S]*?)```", raw):
            try:
                data = json.loads(match.strip())
                if isinstance(data, list):
                    return data
            except Exception:
                continue

        for match in re.findall(r"\[\s*\{[\s\S]*?\}\s*\]", raw):
            try:
                data = json.loads(match)
                if isinstance(data, list) and data:
                    return data
            except Exception:
                continue

        cleaned = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            data = json.loads(cleaned)
            if isinstance(data, list):
                return data
        except Exception:
            pass

        return []

    # ------------------------------------------------------------------
    # Build Task objects
    # ------------------------------------------------------------------

    def _build_tasks(self, task_dicts: list[dict]) -> list[Task]:
        worker_map = {
            "researcher":  WorkerType.RESEARCHER,
            "summarizer":  WorkerType.SUMMARIZER,
            "coder":       WorkerType.CODER,
            "browser":     WorkerType.BROWSER,
            "synthesizer": WorkerType.SYNTHESIZER,
        }

        # Keep only dict entries, and no more than MAX_TASKS
        task_dicts = [td for td in task_dicts if isinstance(td, dict)]
        if len(task_dicts) > MAX_TASKS:
            print(f"[Planner] Plan had {len(task_dicts)} tasks — keeping the first {MAX_TASKS}")
            task_dicts = task_dicts[:MAX_TASKS]

        name_to_id: dict[str, str] = {}
        tasks: list[Task] = []

        for td in task_dicts:
            task_name = td.get("name", td.get("id", "unnamed_task"))
            task_description = td.get("description", td.get("task", ""))
            worker = worker_map.get(
                str(td.get("worker", "researcher")).lower().strip(),
                WorkerType.RESEARCHER,
            )

            # The browser worker can only read a page it has a URL for.
            # Without a URL it would return nothing, so use the researcher.
            if worker == WorkerType.BROWSER and not _URL_PATTERN.search(task_description):
                print(f"[Planner] '{task_name}' asked for the browser but has no URL → using researcher")
                worker = WorkerType.RESEARCHER

            task = Task(
                name=task_name,
                description=task_description,
                worker=worker,
                dependencies=[],
            )
            tasks.append(task)
            name_to_id[task.name] = task.id

        for task, td in zip(tasks, task_dicts):
            deps = td.get("dependencies", td.get("depends_on", []))
            if not isinstance(deps, list):
                deps = []

            resolved: list[str] = []
            for d in deps:
                if d == task.name:
                    print(f"[Planner] '{task.name}' depends on itself → removed")
                elif d not in name_to_id:
                    print(f"[Planner] '{task.name}' depends on unknown task '{d}' → removed")
                elif name_to_id[d] not in resolved:
                    resolved.append(name_to_id[d])
            task.dependencies = resolved

        self._break_cycles(tasks)
        return tasks

    # ------------------------------------------------------------------
    # Cycle check
    # ------------------------------------------------------------------

    def _break_cycles(self, tasks: list[Task]) -> None:
        """
        If tasks depend on each other in a circle, none of them can ever
        start. Find them and remove the links between the stuck tasks so
        they can run.
        """
        done: set[str] = set()
        progress = True
        while progress:
            progress = False
            for t in tasks:
                if t.id not in done and all(d in done for d in t.dependencies):
                    done.add(t.id)
                    progress = True

        stuck = [t for t in tasks if t.id not in done]
        if not stuck:
            return

        by_id = {t.id: t for t in stuck}

        def reaches_itself(start_id: str) -> bool:
            seen: set[str] = set()
            stack = [start_id]
            while stack:
                cur = stack.pop()
                for d in by_id[cur].dependencies:
                    if d == start_id:
                        return True
                    if d in by_id and d not in seen:
                        seen.add(d)
                        stack.append(d)
            return False

        # Only tasks that are really inside a circle lose their links to each
        # other. A task that just waits on a circle keeps its dependency.
        in_cycle = {t.id for t in stuck if reaches_itself(t.id)}
        print(f"[Planner] WARNING: circular dependencies in {[by_id[i].name for i in in_cycle]} — breaking them")
        for t in stuck:
            if t.id in in_cycle:
                t.dependencies = [d for d in t.dependencies if d not in in_cycle]

planner = PlannerAgent()