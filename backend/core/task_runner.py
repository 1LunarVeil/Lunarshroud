"""Runs scheduled tasks while the launcher is up: one loop, one run at a time.

Shape borrowed from the reference implementation (Unsloth Studio's scheduler): a
single background loop, **one run at a time** so two tasks never fight over the GPU,
and every run filed as a new chat. All arithmetic and persistence here is our own;
this module performs no storage access of its own — it delegates to
``storage.scheduled_tasks_db``.

Deliberate properties, each answering a failure this feature can actually cause:

- **Never catch up on a backlog.** A machine that slept for a day finds one due
  deadline, runs it **once**, and jumps the schedule forward. Replaying every missed
  hour would spend a day of GPU time the moment the user opens the app.
- **The deadline advances before the run.** A slow or failing run must not make the
  same task due again on the next tick.
- **A run that finds no instance fails with a reason**, not silently.
- **A stale ``running`` row is reclaimed.** A killed process leaves one behind;
  without this the task would be permanently blocked by its own ghost.
- **No tools.** The prompt is sent as a plain chat turn, so an unattended fire cannot
  write a file or run a command. This is structural, not a policy flag: the request
  body is built here and never carries a ``tools`` key.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from typing import Any

from storage import scheduled_tasks_db as store

from core import chat_collect, chat_proxy, chat_store, model_residency, schedule_rules

LOGGER = logging.getLogger("lunarshroud.backend.task_runner")

# The loop's longest sleep. A laptop's clock stops while asleep, so a deadline that
# passed meanwhile starts at most this late — and it is never replayed in full.
POLL_SECONDS = 60.0
# Floor after a pass that claimed nothing, so an unclaimable due task cannot spin.
MIN_SLEEP_SECONDS = 1.0

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_STARTED = False

# Sampling parameters a scheduled run may use. Deliberately a small explicit set:
# the point of the list is that ``tools`` and ``messages`` can never appear in a
# request this module builds.
_SAMPLING_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "max_tokens",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "seed",
)


class TaskError(RuntimeError):
    """A run that ended without a chat. `code` is a reason the UI words itself."""

    def __init__(
        self,
        code: str,
        message: str = "",
        conversation_id: str | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        # The conversation already created before a model call failed, so the
        # run row can point at the partial history instead of orphaning it.
        self.conversation_id = conversation_id


def _validate_prompt(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("prompt is required")
    if len(text) > store.MAX_PROMPT_CHARS:
        raise ValueError(
            "prompt must be at most " + str(store.MAX_PROMPT_CHARS) + " characters"
        )
    return text


def _first_run(schedule: schedule_rules.Schedule, now_ms: float) -> float | None:
    return schedule_rules.next_run_after(schedule, after_ms=now_ms)


def _label(schedule: dict[str, Any]) -> str:
    try:
        return schedule_rules.describe(schedule_rules.parse_schedule(schedule))
    except schedule_rules.InvalidSchedule:
        # A hand-edited row must render, not break the whole list.
        return "invalid"


def list_tasks() -> list[dict[str, Any]]:
    tasks = store.list_tasks()
    for task in tasks:
        task["schedule_label"] = _label(task["schedule"])
    return tasks


def get_task(task_id: Any) -> dict[str, Any] | None:
    task = store.get_task(str(task_id))
    if task is not None:
        task["schedule_label"] = _label(task["schedule"])
    return task


def _validate_once_future(
    parsed: schedule_rules.Schedule, now_ms: float
) -> None:
    """A once schedule carrying `run_at` must point into the future."""
    if parsed.kind == "once" and parsed.run_at > 0 and parsed.run_at <= now_ms:
        raise ValueError("run_at must be in the future")


def _norm_model(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.abspath(text))


def _model_identity_for_path(path: Any) -> tuple[str | None, str | None]:
    text = str(path or "").strip()
    if not text:
        return None, None
    key: str | None = None
    try:
        from core.config_resolver import model_identity

        key = model_identity(text)
    except Exception:  # noqa: BLE001 - contract field is best-effort
        key = None
    return text, key


def _model_identity_for_instance(instance: Any) -> tuple[str | None, str | None]:
    params = getattr(instance, "params", None)
    model_path = str(params.get("model") or "") if isinstance(params, dict) else ""
    if not model_path:
        model_path = str(getattr(instance, "model_path", "") or "")
    if not model_path:
        return None, None
    key = getattr(instance, "model_key", None) or None
    if key is None:
        _path, key = _model_identity_for_path(model_path)
    return model_path, str(key) if key else None


def _resolve_chain(manager: Any, instance_id: str) -> list[Any]:
    """Follow replaced_by (preferring the manager's public chain resolver)."""
    resolver = getattr(manager, "resolve_instance_chain", None)
    if callable(resolver):
        try:
            chain = resolver(str(instance_id))
        except Exception:  # noqa: BLE001 - fall back to the attribute walk
            chain = None
        if isinstance(chain, list):
            return chain
    chain: list[Any] = []
    seen: set[str] = set()
    current = manager.get_instance(str(instance_id))
    while current is not None and getattr(current, "id", None) not in seen:
        chain.append(current)
        seen.add(str(getattr(current, "id", "")))
        nxt = getattr(current, "replaced_by", None)
        if not nxt:
            break
        try:
            current = manager.get_instance(str(nxt))
        except Exception:  # noqa: BLE001
            current = None
    return chain


def _resolve_model_at_creation(
    instance_id: Any, explicit_model: Any = None
) -> tuple[str | None, str | None]:
    """Freeze the task's model target at creation time.

    A pinned instance contributes its model (following a restart chain to the
    current generation). Without a pin, the most recently started running chat
    instance is the model the user was just using. Failures are non-fatal: old
    rows / tests without a manager keep the legacy ``model=None`` behaviour.
    """
    if isinstance(explicit_model, str) and explicit_model.strip():
        return _model_identity_for_path(explicit_model.strip())
    try:
        import main

        manager = main.get_process_manager()
    except Exception:  # noqa: BLE001 - creation must not depend on a live manager
        return None, None
    try:
        instance = None
        if instance_id:
            chain = _resolve_chain(manager, str(instance_id))
            if chain:
                instance = chain[-1]
        else:
            status_running = main.InstanceStatus.RUNNING
            candidates = []
            for item in manager.list_instances():
                if getattr(item, "status", None) != status_running:
                    continue
                if not getattr(item, "is_serving_model", True):
                    continue
                candidates.append(item)
            candidates.sort(
                key=lambda item: getattr(item, "started_at", 0.0) or 0.0,
                reverse=True,
            )
            instance = candidates[0] if candidates else None
        if instance is not None:
            return _model_identity_for_instance(instance)
    except Exception:  # noqa: BLE001 - creation must not fail on manager quirks
        LOGGER.debug("could not resolve scheduled task model target", exc_info=True)
    return None, None


def create_task(
    name: Any,
    prompt: Any,
    schedule: Any,
    instance_id: Any = None,
    enabled: bool = True,
    model: Any = None,
) -> dict[str, Any]:
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    clean_name = " ".join(str(name or "").split())[:120]
    if not clean_name:
        raise ValueError("task name is required")
    text = _validate_prompt(prompt)
    parsed = schedule_rules.parse_schedule(schedule)
    now_ms = time.time() * 1000
    _validate_once_future(parsed, now_ms)
    if store.count_tasks() >= store.MAX_TASKS:
        raise ValueError("scheduled task limit reached: maximum is " + str(store.MAX_TASKS))
    task_id = "task_" + uuid.uuid4().hex[:20]
    target_model, target_model_key = _resolve_model_at_creation(instance_id, model)
    store.insert_task(
        task_id,
        clean_name,
        text,
        schedule if isinstance(schedule, dict) else {},
        _first_run(parsed, now_ms),
        str(instance_id)[:64] if instance_id else None,
        enabled,
        target_model,
        target_model_key,
    )
    return get_task(task_id)  # type: ignore[return-value]


def update_task(task_id: Any, updates: Any) -> dict[str, Any]:
    if not isinstance(updates, dict):
        raise ValueError("updates must be an object")
    allowed = {"name", "prompt", "schedule", "instance_id", "enabled", "model"}
    unknown = set(updates) - allowed
    if unknown:
        raise ValueError("unsupported task field(s): " + ", ".join(sorted(unknown)))
    # Validate strictly-typed fields *before* mutating any column so a rejected
    # request never partially applies name/prompt/schedule changes.
    if "enabled" in updates and not isinstance(updates["enabled"], bool):
        raise ValueError("enabled must be a boolean")

    key = str(task_id)
    current = store.get_task(key)
    if current is None:
        raise KeyError(key)

    if "name" in updates:
        clean_name = " ".join(str(updates["name"] or "").split())[:120]
        if not clean_name:
            raise ValueError("task name is required")
        store.set_name(key, clean_name)
    if "prompt" in updates:
        store.set_prompt(key, _validate_prompt(updates["prompt"]))
    if "schedule" in updates:
        parsed = schedule_rules.parse_schedule(updates["schedule"])
        now_ms = time.time() * 1000
        _validate_once_future(parsed, now_ms)
        store.set_schedule(
            key,
            updates["schedule"] if isinstance(updates["schedule"], dict) else {},
            _first_run(parsed, now_ms),
        )
    model_explicitly_set = False
    if "model" in updates:
        raw_model = updates["model"]
        target_model, target_model_key = _model_identity_for_path(raw_model)
        store.set_model(key, target_model, target_model_key)
        model_explicitly_set = True
    if "instance_id" in updates:
        raw = updates["instance_id"]
        store.set_instance(key, str(raw)[:64] if raw else None)
        if not model_explicitly_set:
            if raw:
                target_model, target_model_key = _resolve_model_at_creation(raw)
                if target_model:
                    store.set_model(key, target_model, target_model_key)
            # Unpinning keeps the already-frozen model target: that is the
            # stable model identity this task was created to use.
    if "enabled" in updates:
        value = updates["enabled"]
        refreshed = store.get_task(key) or current
        next_run = None
        if value:
            try:
                next_run = _first_run(
                    schedule_rules.parse_schedule(refreshed["schedule"]),
                    time.time() * 1000,
                )
            except schedule_rules.InvalidSchedule:
                next_run = None
        store.set_enabled(key, value, next_run)
    return get_task(key)  # type: ignore[return-value]


def delete_task(task_id: Any) -> bool:
    return store.delete_task(str(task_id))


def list_runs(task_id: Any, limit: int = store.RUN_HISTORY_LIMIT) -> list[dict[str, Any]]:
    return store.list_runs(str(task_id), limit)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _pick_instance(task: dict[str, Any]) -> Any:
    """The instance this run talks to.

    A pinned id must be running; without a pin, any **chat-capable** running
    instance will do. Both failures are reported rather than silently skipped: a
    task that never ran is something the user has to be able to see.

    **Knowledge-base services are excluded** (audit M11, 2026-11-29). They are
    ordinary `ProcessManager` instances named `[KB] …`, and an embedding/rerank
    server does not implement `/v1/chat/completions` — so the "most recently
    started" pick would select it and the task would fail with a 400 every tick.
    Worse, it is the *likely* pick: a knowledge index usually starts one right
    before a scheduled task fires.

    The filter is `is_serving_model`, not a name prefix check of our own, so the
    rule lives in one place: that property is also what the gateway's model list and
    the chat page's instance dropdown use. A pinned but non-serving instance is
    refused with a readable reason rather than silently swapped, because the user
    named it.
    """
    import main

    manager = main.get_process_manager()

    def running(instance: Any) -> bool:
        return instance is not None and instance.status == main.InstanceStatus.RUNNING

    def chat_capable(instance: Any) -> bool:
        return running(instance) and bool(getattr(instance, "is_serving_model", True))

    target_model = str(task.get("model") or "").strip()
    target_key = str(task.get("model_key") or "").strip()
    has_model_target = bool(target_model or target_key)

    def matches_model(instance: Any) -> bool:
        if target_model:
            params = getattr(instance, "params", None)
            instance_model = (
                str(params.get("model") or "") if isinstance(params, dict) else ""
            )
            if not instance_model:
                instance_model = str(getattr(instance, "model_path", "") or "")
            if instance_model and _norm_model(instance_model) == _norm_model(target_model):
                return True
            if not target_key:
                return False
        if target_key:
            instance_key = str(getattr(instance, "model_key", "") or "").lower()
            if instance_key and instance_key == target_key.lower():
                return True
        return False

    def matching_model_candidates() -> list[Any]:
        matches = [
            item
            for item in manager.list_instances()
            if chat_capable(item) and matches_model(item)
        ]
        matches.sort(key=lambda item: item.started_at or 0.0, reverse=True)
        return matches

    def not_chat_capable() -> TaskError:
        return TaskError(
            "instance_not_chat_capable",
            "the chosen instance is an embedding/rerank or knowledge service and "
            "cannot answer chat completions",
        )

    pinned = task.get("instance_id")
    if pinned:
        chain = _resolve_chain(manager, str(pinned))
        if chain:
            tail = chain[-1]
            if has_model_target and not matches_model(tail):
                # A chain normally keeps the same model, but if a hand-edited
                # task crossed models prefer a running generation that matches
                # the frozen model intent.
                for item in reversed(chain):
                    if chat_capable(item) and matches_model(item):
                        return item
                matches = matching_model_candidates()
                if matches:
                    return matches[0]
                raise TaskError(
                    "model_not_running",
                    f"the task's model is not running: {target_model or target_key}",
                )
            if not running(tail):
                # If the tail was itself replaced but that successor has been
                # pruned, a running instance of the same frozen model is still
                # the right target. A plain stopped pin stays stopped.
                if getattr(tail, "replaced_by", None) and has_model_target:
                    matches = matching_model_candidates()
                    if matches:
                        return matches[0]
                raise TaskError("instance_stopped", "the chosen instance is not running")
            if not getattr(tail, "is_serving_model", True):
                raise not_chat_capable()
            return tail
        # Pinned row refers to an instance record that no longer exists. If the
        # task froze a model, a running instance of that same model is the
        # stable target (e.g. the old record was pruned after a restart).
        if has_model_target:
            matches = matching_model_candidates()
            if matches:
                return matches[0]
        raise TaskError("instance_missing", "the chosen instance no longer exists")

    if has_model_target:
        matches = matching_model_candidates()
        if matches:
            return matches[0]
        if target_model:
            loaded = _load_model_on_demand(target_model)
            if loaded is not None:
                return loaded
        raise TaskError(
            "model_not_running",
            f"the task's model is not running: {target_model or target_key}",
        )

    candidates = [item for item in manager.list_instances() if chat_capable(item)]
    if not candidates:
        raise TaskError(
            "no_instance",
            "no running chat-capable instance is available",
        )
    # Deterministic pick: the most recently started one (legacy unpinned rows
    # with no frozen model target only).
    candidates.sort(key=lambda item: item.started_at or 0.0, reverse=True)
    return candidates[0]


def _load_model_on_demand(model_path: str) -> Any | None:
    """Bring the task's frozen model up through residency when nothing serves it."""
    text = str(model_path or "").strip()
    if not text or not os.path.isfile(text):
        return None
    try:
        handle = model_residency.acquire(text)
    except Exception as error:  # noqa: BLE001 - surface as a readable task failure
        message = str(error).strip() or type(error).__name__
        raise TaskError(
            "model_not_running",
            f"the task's model is not running and could not be loaded: {message}",
        ) from error
    import main

    manager = main.get_process_manager()
    instance = manager.get_instance(str(getattr(handle, "instance_id", "")))
    if (
        instance is not None
        and getattr(instance, "status", None) == main.InstanceStatus.RUNNING
        and getattr(instance, "is_serving_model", True)
    ):
        return instance
    raise TaskError(
        "model_not_running",
        f"the task's model is not running: {text}",
    )


def _request_payload(instance: Any, prompt: str) -> dict[str, Any]:
    """The body for one scheduled turn: one user message, **no tools**.

    Sampling values come from the instance snapshot so a task behaves like the
    instance it targets. Tools are absent by construction — see the module docstring.
    """
    params = instance.params or {}
    body: dict[str, Any] = {"model": str(params.get("model") or "")}
    for key in _SAMPLING_KEYS:
        if key in params and params[key] is not None:
            body[key] = params[key]
    body["messages"] = [{"role": "user", "content": prompt}]
    return chat_proxy.normalize_chat_payload(body)


def _stats(elapsed_ms: float, usage: Any) -> dict[str, Any]:
    stats: dict[str, Any] = {"elapsed_ms": round(elapsed_ms, 1)}
    if not isinstance(usage, dict):
        return stats
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            stats[key] = value
    completion = stats.get("completion_tokens")
    if isinstance(completion, (int, float)) and elapsed_ms > 0:
        stats["predicted_per_second"] = round(completion / (elapsed_ms / 1000.0), 2)
    return stats


def _execute(task: dict[str, Any]) -> str:
    """Run one task and return the conversation id it filed its answer in."""
    instance = _pick_instance(task)
    # Legacy/unpinned rows created before any model was running still get a
    # stable target on their first run; otherwise a later-started model could
    # silently steal the task.
    if not task.get("model") and not task.get("model_key") and task.get("id"):
        frozen_model, frozen_key = _model_identity_for_instance(instance)
        if frozen_model:
            store.set_model(str(task["id"]), frozen_model, frozen_key)
            task["model"] = frozen_model
            task["model_key"] = frozen_key
    payload = _request_payload(instance, task["prompt"])

    params = instance.params or {}
    conversation = chat_store.create_conversation(
        title=task["name"],
        instance_id=str(instance.id),
        model=str(params.get("model") or ""),
        params={},
    )
    conversation_id = str(conversation["id"])
    lease_held = False
    try:
        chat_store.append_message(conversation_id, "user", task["prompt"])
        # Hold the residency lease for the whole model call: an on-demand
        # instance used by a scheduled task must not be evicted/unloaded
        # mid-stream by LRU or the idle reaper. Must be released in `finally`
        # on success, failure, retry and timeout alike.
        try:
            model_residency.begin_use(str(instance.id))
            lease_held = True
        except Exception:  # noqa: BLE001 - unknown/manual instances are fine
            LOGGER.debug("could not begin residency use for %s", instance.id, exc_info=True)
        started = time.time()
        reply = asyncio.run(chat_collect.collect_reply(instance, payload))
        elapsed_ms = (time.time() - started) * 1000.0

        content = str(reply.get("content") or "")
        if not content.strip():
            raise TaskError(
                "empty_reply",
                "the model returned no text",
                conversation_id=conversation_id,
            )
        chat_store.append_message(
            conversation_id,
            "assistant",
            content,
            stats=_stats(elapsed_ms, reply.get("usage")),
            reasoning=str(reply.get("reasoning") or ""),
        )
        return conversation_id
    except TaskError as error:
        if error.conversation_id is None:
            error.conversation_id = conversation_id
        raise
    except BaseException as error:
        # Carry the already-created conversation to run_once even for generic
        # exceptions (HTTPException, RuntimeError, CancelledError, ...), so the
        # failed run row links to its partial history instead of orphaning it.
        try:
            error.conversation_id = conversation_id
        except Exception:  # noqa: BLE001 - some built-in exception types reject attrs
            pass
        raise
    finally:
        if lease_held:
            try:
                model_residency.end_use(str(instance.id))
            except Exception:  # noqa: BLE001 - release must not mask the real error
                LOGGER.debug("could not end residency use for %s", instance.id, exc_info=True)


def _error_text(error: BaseException, limit: int = 500) -> str:
    """A readable non-empty failure message for the run history."""
    text = str(error).strip()
    if not text:
        detail = getattr(error, "detail", None)
        if detail is not None:
            text = str(detail).strip()
    if not text:
        name = type(error).__name__
        rendered = repr(error)
        text = name if rendered == f"{name}()" else f"{name}: {rendered}"
    if not text:
        text = "scheduled task failed"
    return text[:limit]


def _advance(task: dict[str, Any]) -> None:
    """Move the deadline forward **before** running.

    Three cases, and conflating them is what makes a scheduler skip or repeat:

    - **Due or past due** → the next deadline is computed strictly after now.
    - **Run early (run-now)** → the original deadline is kept. A manual run is an
      extra run, not a consumption of the next scheduled one; advancing it here
      would silently skip the occurrence the user was waiting for.
    - **One-off** → always cleared and disabled. It has fired; leaving it enabled
      with no deadline would look like a broken recurring task forever.
    """
    now_ms = time.time() * 1000.0
    try:
        parsed = schedule_rules.parse_schedule(task["schedule"])
    except schedule_rules.InvalidSchedule:
        store.set_next_run(str(task["id"]), None)
        return

    if parsed.kind == "once":
        store.set_next_run(str(task["id"]), None)
        store.set_enabled(str(task["id"]), False, None)
        return

    current = task.get("next_run_at")
    due = isinstance(current, (int, float)) and current <= now_ms
    if not due:
        return
    following = schedule_rules.next_run_after(
        parsed, after_ms=now_ms, anchor_ms=task.get("anchored_at")
    )
    store.set_next_run(str(task["id"]), following)


def run_once(task_id: Any) -> dict[str, Any]:
    """Claim and execute one task now. Raises `TaskError` with a readable code."""
    task = store.get_task(str(task_id))
    if task is None:
        raise KeyError(str(task_id))
    _advance(task)
    run = store.start_run(str(task["id"]))
    try:
        conversation_id = _execute(task)
    except TaskError as error:
        message = _error_text(error)
        store.finish_run(
            str(run["id"]),
            status="failed",
            conversation_id=error.conversation_id,
            error=message,
            error_code=error.code,
        )
        raise
    except Exception as error:  # noqa: BLE001 - filed, then reported
        LOGGER.exception("scheduled task failed: %s", task["id"])
        message = _error_text(error)
        conversation_id = getattr(error, "conversation_id", None)
        store.finish_run(
            str(run["id"]),
            status="failed",
            conversation_id=conversation_id,
            error=message,
            error_code="run_failed",
        )
        raise TaskError(
            "run_failed", message, conversation_id=conversation_id
        ) from error
    store.finish_run(str(run["id"]), status="ok", conversation_id=conversation_id)
    store.prune_runs(str(task["id"]))
    return {"run_id": run["id"], "conversation_id": conversation_id}


def _reclaim_stale() -> None:
    """Mark abandoned `running` rows failed so a task is not blocked by its ghost."""
    for run in store.stale_runs():
        store.finish_run(
            str(run["id"]),
            status="failed",
            error="the run was interrupted before it finished",
            error_code="interrupted",
        )
        store.prune_runs(str(run["task_id"]))


def tick(now: float | None = None) -> bool:
    """One pass: reclaim stale runs, then execute at most one due task.

    Returns True when a task was run, so the loop can sleep minimally after work.
    """
    _reclaim_stale()
    moment = time.time() if now is None else now
    due = store.due_task_ids(moment)
    if not due:
        return False
    task_id = due[0]
    try:
        run_once(task_id)
        return True
    except TaskError as error:
        # Already filed on the run row; the list shows it. Keep the loop alive.
        LOGGER.warning("scheduled task %s could not run: %s", task_id, error.code)
        return True
    except Exception:  # noqa: BLE001 - a bad row must not kill the loop
        LOGGER.exception("scheduled task %s raised", task_id)
        return True


def _loop() -> None:
    while not _STOP.is_set():
        worked = False
        try:
            worked = tick()
        except Exception:  # noqa: BLE001 - the loop outlives any single failure
            LOGGER.exception("scheduled task loop pass failed")
        delay = MIN_SLEEP_SECONDS if worked else POLL_SECONDS
        _STOP.wait(delay)


def start() -> None:
    """Start the loop once. A second call is a no-op."""
    global _THREAD, _STARTED
    with _LOCK:
        if _STARTED and _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        store.init_db()
        _THREAD = threading.Thread(target=_loop, name="scheduled-tasks", daemon=True)
        _THREAD.start()
        _STARTED = True


def stop(timeout: float = 5.0) -> None:
    global _STARTED
    with _LOCK:
        _STOP.set()
        thread = _THREAD
        _STARTED = False
    if thread is not None and thread.is_alive():
        thread.join(timeout)
