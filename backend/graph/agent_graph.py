"""
agent_graph.py — The LangGraph StateGraph definition.

Nodes are workers (researcher, coder, summarizer, browser), plus a
synthesizer node and a final_output node. A router function decides
which node runs next, based on which tasks are ready.

Routing:
  - 1 task      : worker -> final_output -> END
  - many tasks  : workers -> synthesizer -> END

Every task that depends on earlier tasks receives their outputs as notes.
"""
import asyncio
from datetime import datetime
from typing import Callable, Awaitable

from langgraph.graph import StateGraph, END
from graph.models import AgentState, Task, TaskStatus, WorkerType
from graph.redis_store import store

WorkerFn = Callable[[Task], Awaitable[str]]

# Most characters taken from one earlier task when passing notes forward
CONTEXT_CHARS_PER_TASK = 3000
# Safety limit for one output inside the synthesizer prompt
SYNTH_CHARS_PER_OUTPUT = 6000


# ---------------------------------------------------------------------------
# Pass outputs of earlier tasks to a task that depends on them
# ---------------------------------------------------------------------------

def build_task_with_context(task: Task, outputs: dict[str, str], names: dict[str, str]) -> Task:
    """
    Return a COPY of the task whose description also holds the outputs of
    the tasks it depends on. The saved task is not changed, so a retry
    never adds the same notes twice.
    """
    if not task.dependencies:
        return task

    parts = []
    for dep_id in task.dependencies:
        text = outputs.get(dep_id)
        if text:
            parts.append(f"[{names.get(dep_id, dep_id)}]\n{text[:CONTEXT_CHARS_PER_TASK]}")

    if not parts:
        return task

    context = "\n\n".join(parts)

    if task.worker in (WorkerType.SUMMARIZER, WorkerType.SYNTHESIZER):
        # These workers work on the notes themselves, so the notes come first
        new_description = f"{context}\n\n--- TASK ---\n{task.description}"
    else:
        # Researcher and coder: the real task stays first, notes are background
        new_description = (
            f"{task.description}\n\n"
            f"--- NOTES FROM EARLIER TASKS (use as background) ---\n\n{context}"
        )

    print(f"[AgentGraph] Passed {len(parts)} earlier output(s) to {task.worker.value} task: {task.name}")
    return task.model_copy(update={"description": new_description})


# ---------------------------------------------------------------------------
# Worker nodes
# ---------------------------------------------------------------------------

def make_worker_node(worker_type: WorkerType, worker_fn: WorkerFn):
    """
    Creates a LangGraph node for one worker type. The node:
      1. Finds all PENDING tasks of this type whose dependencies are done
      2. Adds notes from earlier tasks to each of them
      3. Runs them in parallel with asyncio.gather
      4. Returns the updated state
    """
    async def node_fn(state: AgentState) -> dict:
        run_id    = state["run_id"]
        tasks     = [Task(**t) for t in state["tasks"]]
        completed = set(state["completed"])
        outputs   = dict(state["outputs"])
        names     = {t.id: t.name for t in tasks}

        my_tasks = [
            t for t in tasks
            if t.worker == worker_type
            and t.status == TaskStatus.PENDING
            and t.is_ready(completed)
        ]

        if not my_tasks:
            return {}

        new_completed = list(state["completed"])
        new_failed    = list(state["failed"])

        async def run_one(task: Task):
            # The worker sees the task with notes; Redis keeps the original text
            worker_task = build_task_with_context(task, outputs, names)

            task.status     = TaskStatus.RUNNING
            task.started_at = datetime.utcnow()
            await store.save_task(run_id, task)
            await store.publish(run_id, {
                "event":   "task_update",
                "task_id": task.id,
                "status":  "running",
                "name":    task.name,
            })

            try:
                output = await worker_fn(worker_task)

                task.status      = TaskStatus.DONE
                task.output      = output
                task.finished_at = datetime.utcnow()
                await store.save_task(run_id, task)
                await store.publish(run_id, {
                    "event":          "task_update",
                    "task_id":        task.id,
                    "status":         "done",
                    "name":           task.name,
                    "output_preview": output[:200],
                })
                return ("done", task.id, output)

            except Exception as exc:
                task.retry_count += 1
                if task.retry_count >= task.max_retries:
                    task.status      = TaskStatus.FAILED
                    task.error       = str(exc)
                    task.finished_at = datetime.utcnow()
                    await store.save_task(run_id, task)
                    await store.publish(run_id, {
                        "event":   "task_update",
                        "task_id": task.id,
                        "status":  "failed",
                        "name":    task.name,
                        "error":   str(exc),
                    })
                    return ("failed", task.id, str(exc))

                # Back to PENDING so the router runs it again
                task.status = TaskStatus.PENDING
                task.error  = str(exc)
                await store.save_task(run_id, task)
                return ("retry", task.id, str(exc))

        results = await asyncio.gather(*[run_one(t) for t in my_tasks])

        for status, task_id, value in results:
            if status == "done":
                new_completed.append(task_id)
                outputs[task_id] = value
            elif status == "failed":
                new_failed.append(task_id)

        all_tasks = await store.get_all_tasks(run_id)
        updated_task_dicts = [t.model_dump(mode="json") for t in all_tasks]

        return {
            "tasks":     updated_task_dicts,
            "completed": new_completed,
            "failed":    new_failed,
            "outputs":   outputs,
        }

    node_fn.__name__ = f"{worker_type.value}_node"
    return node_fn


# ---------------------------------------------------------------------------
# Synthesizer node (many tasks)
# ---------------------------------------------------------------------------

def make_synthesizer_node(worker_fn: WorkerFn):
    """
    Runs last. Merges all outputs into the final answer and saves the run
    to MongoDB (the synthesizer agent needs run_id and goal for that).
    """
    async def synthesizer_node(state: AgentState) -> dict:
        run_id  = state["run_id"]
        outputs = state["outputs"]
        goal    = state["goal"]
        tasks   = [Task(**t) for t in state["tasks"]]

        done_outputs = []
        for task in tasks:
            if task.id in outputs and task.worker != WorkerType.SYNTHESIZER:
                text = outputs[task.id][:SYNTH_CHARS_PER_OUTPUT]
                done_outputs.append(f"[{task.name}]\n{text}")

        if not done_outputs:
            return {"final_output": "No agent outputs to synthesize."}

        synth_task = Task(
            name="Synthesize",
            description="\n\n".join(done_outputs),
            worker=WorkerType.SYNTHESIZER,
        )

        try:
            from agents.synthesizer import synthesizer_agent
            final_output = await synthesizer_agent.run(synth_task, run_id=run_id, goal=goal)
        except Exception as e:
            final_output = "## Research Results\n\n" + "\n\n---\n\n".join(done_outputs)
            print(f"[Synthesizer] Failed, using raw fallback: {e}")
            try:
                from db.mongo import mongo_db
                await mongo_db.save_run_output(run_id, goal, final_output)
            except Exception:
                pass

        await store.set_final_output(run_id, final_output)
        await store.publish(run_id, {
            "event":  "final_output",
            "run_id": run_id,
            "data":   {"output": final_output},
        })
        await store.publish(run_id, {
            "event":  "run_completed",
            "run_id": run_id,
            "data":   {},
        })

        return {"final_output": final_output}

    return synthesizer_node


# ---------------------------------------------------------------------------
# Final output node (single task, no synthesizer)
# ---------------------------------------------------------------------------

def make_final_output_node():
    """
    Terminal node for runs with one task. Publishes that task's output
    directly and saves it to MongoDB so it appears in history.
    """
    async def final_output_node(state: AgentState) -> dict:
        run_id  = state["run_id"]
        outputs = state["outputs"]
        goal    = state["goal"]
        tasks   = [Task(**t) for t in state["tasks"]]

        final_output = ""
        for task in tasks:
            if task.id in outputs:
                final_output = outputs[task.id]
                break

        if not final_output:
            final_output = "No output produced."

        print(f"[FinalOutput] Publishing final output directly ({len(final_output)} chars)")

        try:
            from db.mongo import mongo_db
            await mongo_db.save_run_output(run_id, goal, final_output)
            print("[FinalOutput] Saved to MongoDB ✓")
        except Exception as e:
            print(f"[FinalOutput] MongoDB save skipped: {e}")

        await store.set_final_output(run_id, final_output)
        await store.publish(run_id, {
            "event":  "final_output",
            "run_id": run_id,
            "data":   {"output": final_output},
        })
        await store.publish(run_id, {
            "event":  "run_completed",
            "run_id": run_id,
            "data":   {},
        })

        return {"final_output": final_output}

    return final_output_node


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

def route_after_workers(state: AgentState) -> str:
    """
    After each worker node, decide what runs next:
      - a pending task is ready      → its worker
      - all done, only 1 task        → final_output
      - all done, many tasks         → synthesizer
      - failures and nothing running → synthesizer (partial results)
    """
    tasks     = [Task(**t) for t in state["tasks"]]
    completed = set(state["completed"])
    failed    = set(state["failed"])

    worker_tasks = [t for t in tasks if t.worker != WorkerType.SYNTHESIZER]
    pending = [t for t in worker_tasks if t.status == TaskStatus.PENDING]

    if not pending:
        if len(worker_tasks) == 1:
            print("[Router] Single task run — routing to final_output (skipping synthesizer)")
            return "final_output"
        return "synthesizer"

    for task in pending:
        if task.is_ready(completed):
            return task.worker.value

    running = [t for t in tasks if t.status == TaskStatus.RUNNING]
    if not running and failed:
        if len(worker_tasks) == 1:
            return "final_output"
        return "synthesizer"

    return "synthesizer"


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------

def build_agent_graph(workers: dict[WorkerType, WorkerFn]):
    """Build and compile the LangGraph StateGraph."""
    builder = StateGraph(AgentState)

    for worker_type, worker_fn in workers.items():
        if worker_type == WorkerType.SYNTHESIZER:
            builder.add_node(worker_type.value, make_synthesizer_node(worker_fn))
        else:
            builder.add_node(worker_type.value, make_worker_node(worker_type, worker_fn))

    builder.add_node("final_output", make_final_output_node())

    builder.set_entry_point(WorkerType.RESEARCHER.value)

    worker_nodes  = [wt.value for wt in WorkerType if wt != WorkerType.SYNTHESIZER]
    possible_next = {wt.value: wt.value for wt in WorkerType}
    possible_next["synthesizer"]  = WorkerType.SYNTHESIZER.value
    possible_next["final_output"] = "final_output"

    for node_name in worker_nodes:
        builder.add_conditional_edges(node_name, route_after_workers, possible_next)

    builder.add_edge(WorkerType.SYNTHESIZER.value, END)
    builder.add_edge("final_output", END)

    return builder.compile()