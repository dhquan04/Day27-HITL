"""Append-only audit storage with PostgreSQL and local JSON backends."""

import csv
import io
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable

from dotenv import load_dotenv

from models import AuditEntry


DEFAULT_AUDIT_PATH = Path(__file__).with_name("audit_log.json")
load_dotenv(Path(__file__).with_name(".env"))


class AuditStore:
    """Persist audit events and replay them in chronological order.

    Set ``DATABASE_URL`` to use PostgreSQL. Without it, the lab uses the local
    JSON file so it remains runnable without infrastructure.
    """

    def __init__(
        self,
        database_url: str | None = None,
        json_path: Path | None = None,
    ) -> None:
        self.database_url = database_url or os.getenv("DATABASE_URL")
        self.json_path = json_path or DEFAULT_AUDIT_PATH
        if self.database_url:
            self._initialize_postgres()

    @property
    def backend_name(self) -> str:
        return "PostgreSQL" if self.database_url else "JSON fallback"

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "DATABASE_URL is set but psycopg is not installed. "
                "Run: pip install 'psycopg[binary]'"
            ) from exc
        return psycopg.connect(self.database_url)

    def _initialize_postgres(self) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id BIGSERIAL PRIMARY KEY,
                    timestamp TIMESTAMPTZ NOT NULL,
                    session_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    confidence DOUBLE PRECISION NOT NULL
                        CHECK (confidence >= 0 AND confidence <= 1),
                    reviewer_id TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    payload JSONB NOT NULL DEFAULT '{}'::jsonb
                )
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS audit_events_session_idx
                ON audit_events (session_id, id)
                """
            )
            cursor.execute(
                """
                CREATE OR REPLACE FUNCTION prevent_audit_event_mutation()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'audit_events is append-only';
                END;
                $$ LANGUAGE plpgsql
                """
            )
            cursor.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_trigger
                        WHERE tgname = 'audit_events_append_only'
                    ) THEN
                        CREATE TRIGGER audit_events_append_only
                        BEFORE UPDATE OR DELETE ON audit_events
                        FOR EACH ROW EXECUTE FUNCTION prevent_audit_event_mutation();
                    END IF;
                END
                $$
                """
            )

    def append(self, entry: AuditEntry) -> None:
        if self.database_url:
            self._append_postgres(entry)
        else:
            self._append_json(entry)

    def _append_postgres(self, entry: AuditEntry) -> None:
        from psycopg.types.json import Jsonb

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit_events (
                    timestamp, session_id, customer_id, event_type, agent_id,
                    action, confidence, reviewer_id, decision, payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    entry.timestamp,
                    entry.session_id,
                    entry.customer_id,
                    entry.event_type,
                    entry.agent_id,
                    entry.action,
                    entry.confidence,
                    entry.reviewer_id,
                    entry.decision,
                    Jsonb(entry.payload),
                ),
            )

    def _read_json(self) -> list[dict]:
        try:
            data = json.loads(self.json_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {self.json_path}") from exc
        if not isinstance(data, list):
            raise ValueError(f"Audit log must contain a JSON array: {self.json_path}")
        return data

    def _append_json(self, entry: AuditEntry) -> None:
        existing = self._read_json()
        existing.append(entry.model_dump())
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=self.json_path.parent,
            prefix="audit_log_",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            json.dump(existing, temporary_file, ensure_ascii=False, indent=2)
            temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, self.json_path)

    def list_events(self, session_id: str | None = None) -> list[dict]:
        if self.database_url:
            return self._list_postgres(session_id)
        events = self._read_json()
        if session_id is not None:
            events = [item for item in events if item.get("session_id") == session_id]
        return events

    def _list_postgres(self, session_id: str | None) -> list[dict]:
        query = """
            SELECT timestamp, agent_id, action, confidence, reviewer_id,
                   decision, session_id, customer_id, event_type, payload
            FROM audit_events
        """
        parameters: tuple = ()
        if session_id is not None:
            query += " WHERE session_id = %s"
            parameters = (session_id,)
        query += " ORDER BY id"
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(query, parameters)
            columns = [description.name for description in cursor.description]
            return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

    def export_csv(self, session_id: str | None = None) -> str:
        events = self.list_events(session_id)
        output = io.StringIO()
        fields = list(AuditEntry.model_fields)
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for event in events:
            serialized = dict(event)
            serialized["payload"] = json.dumps(
                serialized.get("payload", {}), ensure_ascii=False
            )
            writer.writerow(serialized)
        return output.getvalue()


def approval_metrics(events: Iterable[dict]) -> dict[str, float | int | bool]:
    """Calculate metrics used to decide whether autonomy may be expanded."""

    human_decisions = [
        event
        for event in events
        if event.get("decision") in {"approve", "reject", "edit"}
    ]
    approvals = sum(event.get("decision") == "approve" for event in human_decisions)
    total = len(human_decisions)
    approval_rate = approvals / total if total else 0.0
    return {
        "reviewed_actions": total,
        "approved_actions": approvals,
        "approval_rate": approval_rate,
        "ready_for_more_autonomy": total >= 20 and approval_rate > 0.90,
    }
