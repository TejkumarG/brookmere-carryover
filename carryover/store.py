"""Atomic output files, a run lock and the append-only undo ledger."""

import json
import os
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone


def dumps(row):
    return json.dumps(row, sort_keys=True, ensure_ascii=False)


def write_atomic(path, text):
    """Write to a temp file in the same directory, fsync, then rename: readers never see a partial file."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=os.path.basename(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_jsonl(path, rows):
    write_atomic(path, "".join(dumps(r) + "\n" for r in rows))


def read_jsonl(path):
    """Read JSONL objects, skipping a torn final line left by an interrupted append and any non-object line."""
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def remove_temp_files(out_dir):
    """Clear temp files left by a run killed mid-write (only called while holding the lock)."""
    for d, _, files in os.walk(out_dir):
        for name in files:
            if name.startswith(".tmp-"):
                os.unlink(os.path.join(d, name))


class LockedError(Exception):
    pass


@contextmanager
def run_lock(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, ".lock")
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                with open(path) as f:
                    pid = int(f.read().strip() or 0)
                if pid <= 0:
                    # a run killed between creating and writing the lock; give a live run time to write its pid
                    if time.time() - os.path.getmtime(path) < 5:
                        raise LockedError(f"another run is starting and holds {path}")
                    raise ValueError("no pid recorded")
                os.kill(pid, 0)
            except PermissionError:
                raise LockedError(f"another run (pid {pid}, another user) holds {path}") from None
            except (ValueError, ProcessLookupError, FileNotFoundError):
                # stale lock from a run that died; take it over
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                continue
            raise LockedError(f"another run (pid {pid}) holds {path}")
    else:
        raise LockedError(f"could not acquire {path}")
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


class Ledger:
    """Append-only record of applied carries and undos. Applying the same carry twice is a no-op."""

    def __init__(self, out_dir):
        self.path = os.path.join(out_dir, "ledger.jsonl")

    def events(self):
        return read_jsonl(self.path)

    def undone(self):
        state = {}
        for ev in self.events():
            if ev.get("event") == "undo":
                state[ev.get("carry_id")] = True
            elif ev.get("event") == "redo":
                state[ev.get("carry_id")] = False
        return frozenset(k for k, v in state.items() if v)

    def applied(self):
        return {ev.get("carry_id") for ev in self.events() if ev.get("event") == "carry"}

    def _append(self, rows):
        if not rows:
            return
        prefix = ""
        if os.path.exists(self.path) and os.path.getsize(self.path) > 0:
            with open(self.path, "rb") as f:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    prefix = "\n"  # isolate a torn line from an interrupted append
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(prefix + "".join(dumps(r) + "\n" for r in rows))
            f.flush()
            os.fsync(f.fileno())

    def record_carries(self, rows, run_id):
        seen = self.applied()
        new = [{"event": "carry", "carry_id": r["carry_id"], "claim_id": r["claim_id"],
                "decision": r["decision"], "source_claim_ids": r["source_claim_ids"], "run_id": run_id}
               for r in rows if r["action"] == "carry" and r["carry_id"] not in seen]
        self._append(new)
        return len(new)

    def undo(self, carry_id, by, note=""):
        if carry_id not in self.applied():
            raise KeyError(f"carry {carry_id} is not in the ledger")
        if carry_id in self.undone():
            return False
        self._append([{"event": "undo", "carry_id": carry_id, "by": by, "note": note,
                       "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}])
        return True

    def redo(self, carry_id, by, note=""):
        if carry_id not in self.applied():
            raise KeyError(f"carry {carry_id} is not in the ledger")
        if carry_id not in self.undone():
            return False
        self._append([{"event": "redo", "carry_id": carry_id, "by": by, "note": note,
                       "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}])
        return True
