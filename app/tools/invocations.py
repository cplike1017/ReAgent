"""Durable claims for keyed tool calls; uncertain outcomes are never retried.

The claim and result are separate transactions. A crash between them leaves a
RUNNING record, deliberately requiring reconciliation instead of repeating effects.
"""
import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.errors import ToolExecutionError, ToolIdempotencyError
from app.session.repository import sqlite_path_from_url, utc_now
from app.tools.schemas import ToolResult


def invocation_fingerprint(tool_name: str, arguments: dict, user_id: str | None) -> str:
    canonical = json.dumps(
        {"tool_name": tool_name, "arguments": arguments, "user_id": user_id},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class InvocationClaim:
    claimed: bool
    status: str
    result: ToolResult | None = None


class SQLiteToolInvocationRepository:
    """Atomic cross-worker claim and persisted result replay for invocation keys."""

    def __init__(self, database_url: str) -> None:
        path = sqlite_path_from_url(database_url)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS tool_invocations (
                invocation_key TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_invocation_status ON tool_invocations(status)")
        # Keep parameters, handler results and client-provided keys out of the review API.
        self._conn.execute("""CREATE TABLE IF NOT EXISTS tool_invocation_reviews (
            review_id TEXT PRIMARY KEY, invocation_key TEXT UNIQUE NOT NULL,
            tool_name TEXT NOT NULL, session_id TEXT, turn_id TEXT, review_after TEXT NOT NULL,
            target_hash TEXT, outcome TEXT, actor TEXT, evidence TEXT, resolved_at TEXT
        )""")
        self._conn.execute("""INSERT OR IGNORE INTO tool_invocation_reviews
            (review_id, invocation_key, tool_name, review_after)
            SELECT lower(hex(randomblob(16))), invocation_key, '',
                   strftime('%Y-%m-%dT%H:%M:%f+00:00', created_at, '+1 hour')
            FROM tool_invocations WHERE status IN ('UNKNOWN','RUNNING')
            AND NOT EXISTS (SELECT 1 FROM tool_invocation_reviews r
                            WHERE r.invocation_key = tool_invocations.invocation_key)""")
        self._conn.commit()

    def claim(self, invocation_key: str, fingerprint: str, *, tool_name: str = "",
              context: dict | None = None, execution_budget: float = 0) -> InvocationClaim:
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT * FROM tool_invocations WHERE invocation_key = ?", (invocation_key,)
                ).fetchone()
                if row is None:
                    now = utc_now()
                    self._conn.execute(
                        "INSERT INTO tool_invocations VALUES (?, ?, 'RUNNING', NULL, ?, ?)",
                        (invocation_key, fingerprint, now, now),
                    )
                    context = context or {}
                    deadline = datetime.now(timezone.utc) + timedelta(seconds=60 + execution_budget)
                    self._conn.execute("""INSERT INTO tool_invocation_reviews
                        (review_id, invocation_key, tool_name, session_id, turn_id, review_after)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                        (uuid4().hex, invocation_key, tool_name, context.get("session_id"),
                         context.get("turn_id"), deadline.isoformat()))
                    self._conn.commit()
                    return InvocationClaim(True, "RUNNING")
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
        if row["fingerprint"] != fingerprint:
            raise ToolIdempotencyError(
                "同一工具调用标识已绑定到不同工具、参数或用户", code="IDEMPOTENCY_CONFLICT"
            )
        result = ToolResult.from_json(row["result"]) if row["result"] else None
        return InvocationClaim(False, row["status"], result)

    def complete(self, invocation_key: str, result: ToolResult) -> None:
        # Serialize before opening a transaction; unsupported results stay uncertain.
        payload = result.to_json()
        self._set_outcome(invocation_key, "COMPLETED", payload)

    def mark_unknown(self, invocation_key: str) -> None:
        self._set_outcome(invocation_key, "UNKNOWN", None)

    def _set_outcome(self, invocation_key: str, status: str, result: str | None) -> None:
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE tool_invocations SET status = ?, result = ?, updated_at = ? "
                "WHERE invocation_key = ? AND status = 'RUNNING'",
                (status, result, utc_now(), invocation_key),
            )
            if updated.rowcount and status == "COMPLETED":
                self._conn.execute("DELETE FROM tool_invocation_reviews WHERE invocation_key = ?",
                                   (invocation_key,))

    _REVIEW_SELECT = """SELECT r.*, i.fingerprint, i.status, i.created_at, i.updated_at
                        FROM tool_invocation_reviews r JOIN tool_invocations i USING(invocation_key)"""

    @staticmethod
    def _public_review(row: sqlite3.Row) -> dict:
        item = {k: row[k] for k in ("review_id", "tool_name", "session_id", "turn_id", "status",
                                    "created_at", "review_after", "outcome", "actor", "evidence", "resolved_at")}
        binding = [row[k] for k in ("review_id", "fingerprint", "status", "updated_at")]
        item["target_hash"] = row["target_hash"] or hashlib.sha256(json.dumps(binding).encode()).hexdigest()
        item["reviewable"] = row["status"] == "UNKNOWN" or (
            row["status"] == "RUNNING" and utc_now() >= row["review_after"])
        return item

    def list_reviews(self, *, resolved: bool, limit: int, offset: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(self._REVIEW_SELECT + """
                WHERE (r.resolved_at IS NOT NULL) = ? AND
                      (i.status IN ('UNKNOWN','RUNNING') OR r.resolved_at IS NOT NULL)
                ORDER BY coalesce(r.resolved_at, i.created_at) DESC, r.review_id LIMIT ? OFFSET ?""",
                (resolved, limit, offset)).fetchall()
        return [self._public_review(row) for row in rows]

    def resolve(self, review_id: str, *, target_hash: str, outcome: str, actor: str, evidence: str) -> dict:
        """Close once against the exact reviewed state. No requeue or tool invocation."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            query = self._REVIEW_SELECT + " WHERE r.review_id = ?"
            row = self._conn.execute(query, (review_id,)).fetchone()
            if not row:
                # A normal completion removes its pending review.
                raise KeyError(review_id)
            item = self._public_review(row)
            if target_hash != item["target_hash"]:
                raise ToolIdempotencyError("调用状态已改变，请刷新列表。")
            if row["resolved_at"] and (row["outcome"], row["actor"], row["evidence"]) == (outcome, actor, evidence):
                return item
            if not item["reviewable"]:
                raise ToolIdempotencyError("该调用仍在执行或已有核对结果。")
            now = utc_now()
            metadata = {"manually_resolved": True, "review_id": review_id}
            if outcome == "succeeded":
                result = ToolResult.ok(row["tool_name"], {"outcome": "confirmed", "original_output_available": False},
                                       metadata=metadata)
            else:
                result = ToolResult.fail(row["tool_name"], ToolExecutionError(
                    "已人工核实调用失败，未重新执行。", code="MANUALLY_CONFIRMED_FAILURE"), metadata=metadata)
            self._conn.execute("""UPDATE tool_invocations SET status='COMPLETED', result=?, updated_at=?
                                WHERE invocation_key=?""", (result.to_json(), now, row["invocation_key"]))
            self._conn.execute("""UPDATE tool_invocation_reviews
                SET target_hash=?, outcome=?, actor=?, evidence=?, resolved_at=? WHERE review_id=?""",
                (target_hash, outcome, actor, evidence, now, review_id))
            return self._public_review(self._conn.execute(query, (review_id,)).fetchone())

    def close(self) -> None:
        with self._lock:
            self._conn.close()
