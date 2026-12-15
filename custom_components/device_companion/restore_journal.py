"""Durable progress for an isolated recovery. No routes, startup tasks or live writer."""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from copy import deepcopy
from hashlib import sha256
import re

from homeassistant.core import CoreState
from homeassistant.helpers.storage import Store

from .archive import ArchiveError, MAX_ARCHIVE, read_archive
from .archive_view import RecordArchiveView
from .const import DOMAIN
from .images import is_managed_image
from .restore_plan import MAX_SELECTION, SelectionRequest, image_dependencies

_KEY = f"{DOMAIN}.restore_journal"
_PHASES = {"applying", "applied", "reverting", "reverted", "review"}
_REASONS = {"manual", "unconfirmed", "reappeared", "record_changed", "record_busy",
            "image_changed", "unsafe_image", "shared_image", "references_unclear"}
_DIGEST = re.compile("[0-9a-f]{64}")
_ID = re.compile("[0-9a-f]{32}")


def _require(condition, code="invalid_restore_journal"):
    if not condition:
        raise ArchiveError(code, 409)


def _validate(jobs):
    """Never let malformed progress authorize a removal."""
    _require(isinstance(jobs, dict))
    pending = 0
    for key, job in jobs.items():
        _require(isinstance(key, str) and _ID.fullmatch(key) and isinstance(job, dict))
        _require(isinstance(job.get("request"), str) and _DIGEST.fullmatch(job["request"]))
        _require(isinstance(job.get("phase"), str) and job["phase"] in _PHASES)
        steps = job.get("steps")
        _require(isinstance(steps, list) and steps)
        phase = job["phase"]
        pending += phase in ("applying", "reverting")
        _require(pending <= 1)
        seen = set()
        states = Counter()
        records = 0
        for step in steps:
            _require(isinstance(step, dict))
            kind, name = step.get("kind"), step.get("key")
            _require(kind in ("record", "image") and isinstance(name, str) and 0 < len(name) <= 255)
            _require(name.strip() and (kind, name) not in seen)
            if kind == "image":
                _require(not records and is_managed_image(name))
            else:
                records += 1
            seen.add((kind, name))
            state = step.get("state")
            _require(state in ("waiting", "writing", "created", "released", "protected", "absent"))
            # Creation walks forward. Only a prefix can be owned, followed by
            # one in-flight write or reversed steps, and finally untouched steps.
            if state in ("created", "writing"):
                _require(len(seen) == states["created"] + 1)
            if state != "waiting":
                _require(not states["waiting"])
            if state == "created":
                _require(isinstance(step.get("proof"), str) and _DIGEST.fullmatch(step["proof"]))
            else:
                _require("proof" not in step)
            if "reason" in step:
                _require(state == "protected" and isinstance(step["reason"], str) and step["reason"] in _REASONS)
            states[state] += 1
        _require(0 < records <= MAX_SELECTION)
        finished = states["released"] + states["absent"] + states["protected"]
        if phase == "applied":
            _require(states["created"] == len(steps))
        elif phase == "applying":
            _require(not finished)
        elif phase in ("review", "reverted"):
            _require(finished + states["waiting"] == len(steps))
            _require(bool(states["protected"]) == (phase == "review"))
        elif states["writing"]:
            _require(not finished)


def _plan(saved, live, selected):
    records = [saved.content["records"][index - 1] for index in selected]
    files = set().union(*(image_dependencies(record)[0] for record in records))
    # Reused files never acquire an ownership receipt, even when shared by many rows.
    new = sorted(files - live.files.keys())
    steps = [{"kind": "image", "key": path.removeprefix("images/"), "state": "waiting"} for path in new]
    steps.extend({"kind": "record", "key": row["entry_id"], "state": "waiting"} for row in records)
    return steps


class RestoreJournal:
    """Coordinate one writer per HA. Only the synthetic HA harness supplies a target."""

    def __init__(self, manager, target):
        self.hass = manager.hass
        self.view = RecordArchiveView(manager)
        self.target = target
        self.lock = self.hass.data[DOMAIN].setdefault("restore_lock", asyncio.Lock())
        self.store = Store(self.hass, 1, _KEY, private=True, atomic_writes=True)

    @asynccontextmanager
    async def _writer(self, operation):
        _require(isinstance(operation, str) and _ID.fullmatch(operation), "invalid_restore_id")
        _require(not self.lock.locked(), "restore_busy")
        async with self.lock:
            self.hass.data[DOMAIN]["restore_active"] = operation
            try:
                yield
            finally:
                self.hass.data[DOMAIN].pop("restore_active", None)

    async def _load(self):
        jobs = await self.store.async_load()
        if jobs is None:
            return {}
        _validate(jobs)
        return deepcopy(jobs)

    async def _save(self, jobs):
        _validate(jobs)
        _require(self.hass.state is CoreState.running, "restore_not_running")
        await self.store.async_save(deepcopy(jobs))
        # Use a separate reader. HA can swallow disk errors or defer a write
        # during shutdown, and the writing Store can return queued data.
        reader = Store(self.hass, 1, _KEY, private=True, read_only=True)
        _require(await reader.async_load() == jobs, "restore_progress_unconfirmed")
        _require(self.hass.state is CoreState.running, "restore_not_running")

    @staticmethod
    def _reason(step, actual):
        if step["state"] in ("released", "absent"):
            return "reappeared"
        if step["state"] == "writing":
            return "unconfirmed"
        if step["kind"] == "image":
            return "unsafe_image" if actual == "unsafe" else "image_changed"
        return "record_busy" if actual == "busy" else "record_changed"

    async def _observed(self, step):
        state = step["state"]
        if state == "protected":
            return state, step.get("reason", "manual")
        if state == "waiting":
            return state, None
        actual = await self.target.async_observe(step)
        if actual is None:
            return state if state in ("released", "absent") else "absent", None
        if state == "created" and actual == step["proof"]:
            return "verified", None
        # A file or ID can reappear after HA finishes its own delayed writes.
        return "protected", self._reason(step, actual)

    async def _report(self, job, *, rows=None):
        counts = Counter()
        for step in job["steps"]:
            state, reason = await self._observed(step)
            counts[state] += 1
            if rows is not None:
                rows.append({"kind": step["kind"], "state": state, "reason": reason})
        phase = job["phase"]
        if phase in ("applying", "reverting"):
            phase = "interrupted"
        elif counts["protected"] or (phase == "applied" and counts["verified"] != len(job["steps"])):
            phase = "review"
        return {"phase": phase, "total": len(job["steps"]),
                **{key: counts[key] for key in ("waiting", "verified", "absent", "protected", "released")}}

    async def async_task_panel(self, number=None):
        """Only expose anonymous, ordered steps. Never return keys, proofs or source data."""
        jobs = await self._load()
        if not jobs and number is None:
            return {"jobs": 0, "task": None}
        if number is None:
            number = len(jobs)
        _require(type(number) is int and 1 <= number <= len(jobs), "unknown_restore_task")
        key = tuple(jobs)[number - 1]
        job = jobs[key]
        phase = job["phase"]
        direction = "apply" if phase in ("applying", "applied") else "rollback"
        rows = []
        if phase in ("applying", "reverting") and self.hass.data[DOMAIN].get("restore_active") == key:
            # A checkpoint is not a verified result. Do not wait behind the active writer.
            for step in job["steps"]:
                reason = step.get("reason", "manual") if step["state"] == "protected" else None
                rows.append({"kind": step["kind"], "state": step["state"], "reason": reason})
        else:
            phase = (await self._report(job, rows=rows))["phase"]
            # Do not combine two snapshots when rollback begins during inspection.
            _require((await self._load()).get(key) == job, "restore_busy")
        return {"jobs": len(jobs), "task": {"number": number, "phase": phase, "direction": direction,
                                            "total": len(rows), "steps": rows}}

    async def async_progress(self):
        """Read the most recent checkpoint without waiting for a running job to finish."""
        jobs = await self._load()
        result = {}
        for key, job in jobs.items():
            state = job["phase"]
            if state in ("applying", "reverting") and self.hass.data[DOMAIN].get("restore_active") != key:
                state = "interrupted"
            counts = Counter(step["state"] for step in job["steps"])
            result[key] = {"phase": state, "total": len(job["steps"]),
                           **{name: counts[name] for name in (
                               "waiting", "writing", "created", "released", "protected", "absent")}}
        return result

    async def async_status(self):
        """Reconcile receipts with the actual instance. Never resume writes on boot."""
        async with self.lock:
            return {key: await self._report(job) for key, job in (await self._load()).items()}

    async def async_apply(self, operation, raw: bytes, numbers: str, revision: str):
        """Recheck the original selection. A replay is a query, never a second insert."""
        _require(isinstance(raw, bytes) and isinstance(numbers, str) and isinstance(revision, str),
                 "invalid_selection")
        _require(0 < len(raw) <= MAX_ARCHIVE, "invalid_archive")
        request = SelectionRequest.parse({"X-HomeAsset-Select": numbers, "X-HomeAsset-Revision": revision})
        _require(request and request.positions, "invalid_selection")
        async with self._writer(operation):
            jobs = await self._load()
            digest = await self.hass.async_add_executor_job(sha256, raw)
            digest.update(f"{revision}:{request.positions}".encode())
            if operation in jobs:
                job = jobs[operation]
                _require(job["request"] == digest.hexdigest(), "restore_request_conflict")
                return await self._report(job)
            _require(not any(j["phase"] in ("applying", "reverting") for j in jobs.values()),
                     "restore_interrupted")
            saved, manifest = await self.hass.async_add_executor_job(read_archive, raw)
            live, report = await self.view.async_preflight(saved, manifest, request)
            steps = await self.hass.async_add_executor_job(_plan, saved, live, report["selection"]["selected"])
            jobs[operation] = job = {"phase": "applying", "request": digest.hexdigest(), "steps": steps}
            await self._save(jobs)
            try:
                for step in steps:
                    step["state"] = "writing"
                    await self._save(jobs)
                    proof = await self.target.async_create(step, raw, saved)
                    _require(isinstance(proof, str) and _DIGEST.fullmatch(proof), "restore_unverified")
                    step.update(state="created", proof=proof)
                    await self._save(jobs)
                _require((await self._report(job))["verified"] == len(steps), "restore_changed")
                job["phase"] = "applied"
                await self._save(jobs)
            except Exception:
                # Use only acknowledged receipts. A cancelled or killed process leaves
                # durable intent for the next explicit check, never an automatic delete.
                durable = await self._load()
                if operation in durable and self.hass.state is CoreState.running:
                    await self._revert(durable, operation)
                raise
            return await self._report(job)

    async def async_rollback(self, operation):
        """Release only verified additions, in reverse order, leaving newer edits intact."""
        async with self._writer(operation):
            jobs = await self._load()
            _require(operation in jobs, "unknown_restore_id")
            return await self._revert(jobs, operation)

    async def _revert(self, jobs, operation):
        job = jobs[operation]
        if job["phase"] in ("reverted", "review"):
            return await self._report(job)
        _require(not any(other != operation and j["phase"] in ("applying", "reverting")
                         for other, j in jobs.items()), "restore_interrupted")
        job["phase"] = "reverting"
        await self._save(jobs)
        for step in reversed(job["steps"]):
            if step["state"] in ("released", "absent", "protected", "waiting"):
                continue
            outcome, reason = await self._observed(step)
            if outcome == "verified":
                # Only an explicit True confirms removal. A refusal may carry a safe reason.
                result = await self.target.async_release(step)
                outcome = "released" if result is True else "protected"
                reason = result if isinstance(result, str) and result in _REASONS else "manual"
            if outcome == "protected":
                step["reason"] = reason
            step.pop("proof", None)
            step["state"] = outcome
            await self._save(jobs)
        job["phase"] = "review" if any(s["state"] == "protected" for s in job["steps"]) else "reverted"
        await self._save(jobs)
        return await self._report(job)
