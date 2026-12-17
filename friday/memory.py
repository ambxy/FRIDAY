"""FRIDAY Session Memory & Audit Log

Provides a dual-purpose SQLite database: audit logging and memory storage.
Vector search is optional and degrades gracefully if unavailable.
"""
import sqlite3
import json
import sys
import time
from pathlib import Path
from typing import Dict, Any, List, Optional


class MemoryStore:
    """SQLite-backed memory store with optional vector search capability."""

    def __init__(self, config):
        """Initialize memory store.

        Args:
            config: FRIDAY Config object.
        """
        self.config = config
        memory_config = config.get_memory_config()

        memory_path = Path(
            memory_config.get(
                "path",
                str(Path.home() / ".config" / "friday" / "memory"),
            )
        )
        memory_path.mkdir(parents=True, exist_ok=True)

        self.db_path = memory_path / "memory.db"

        self.vector_available = False
        self.chroma_client = None
        self.collection = None
        self._init_vector_store(memory_config)
        self._init_sqlite()

    def _init_vector_store(self, memory_config: Dict[str, Any]) -> None:
        """Initialize vector store (ChromaDB) if available."""
        try:
            import chromadb
            from chromadb.config import Settings

            store_path = memory_config.get(
                "path",
                str(Path.home() / ".config" / "friday" / "memory"),
            )

            self.chroma_client = chromadb.PersistentClient(
                path=store_path,
                settings=Settings(anonymized_telemetry=False),
            )
            self.collection = self.chroma_client.get_or_create_collection(
                name="friday_memory",
                metadata={"hnsw:space": "cosine"},
            )
            self.vector_available = True
        except ImportError:
            self.vector_available = False
        except Exception as e:
            print(f"Warning: Vector store unavailable: {e}", file=sys.stderr)
            self.vector_available = False

    def _init_sqlite(self) -> None:
        """Initialize SQLite schema."""
        conn = self._get_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    prompt TEXT,
                    ir TEXT,
                    adapter TEXT,
                    command TEXT,
                    stdout TEXT,
                    stderr TEXT,
                    returncode INTEGER,
                    approval_requested INTEGER DEFAULT 0,
                    approval_granted INTEGER DEFAULT 0,
                    duration_ms REAL,
                    session_id TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    start_time REAL NOT NULL,
                    end_time REAL,
                    goal TEXT,
                    provider TEXT,
                    model TEXT,
                    success INTEGER DEFAULT 0,
                    notes TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_audit_timestamp
                    ON audit_log(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_audit_session
                    ON audit_log(session_id);
                CREATE INDEX IF NOT EXISTS idx_sessions_start
                    ON sessions(start_time DESC);
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def log_action(
        self,
        session_id: str,
        prompt: Optional[str] = None,
        ir: Optional[Dict[str, Any]] = None,
        adapter: Optional[str] = None,
        command: Optional[str] = None,
        stdout: Optional[str] = None,
        stderr: Optional[str] = None,
        returncode: Optional[int] = None,
        approval_requested: bool = False,
        approval_granted: bool = False,
        duration_ms: Optional[float] = None,
        error: Optional[str] = None,
    ) -> None:
        """Log an action to the audit log."""
        conn = self._get_connection()
        try:
            conn.execute(
                """INSERT INTO audit_log
                (timestamp, prompt, ir, adapter, command, stdout, stderr,
                 returncode, approval_requested, approval_granted,
                 duration_ms, session_id, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    time.time(),
                    prompt,
                    json.dumps(ir) if ir else None,
                    adapter,
                    command,
                    stdout,
                    stderr,
                    returncode,
                    1 if approval_requested else 0,
                    1 if approval_granted else 0,
                    duration_ms,
                    session_id,
                    error,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def start_session(
        self,
        goal: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
    ) -> str:
        """Start a new session and return its ID."""
        session_id = f"sess_{int(time.time() * 1000)}"
        conn = self._get_connection()
        try:
            conn.execute(
                """INSERT INTO sessions (session_id, start_time, goal, provider, model)
                VALUES (?, ?, ?, ?, ?)""",
                (session_id, time.time(), goal, provider, model),
            )
            conn.commit()
        finally:
            conn.close()
        return session_id

    def end_session(
        self,
        session_id: str,
        success: bool = True,
        notes: Optional[str] = None,
    ) -> None:
        """End a session."""
        conn = self._get_connection()
        try:
            conn.execute(
                "UPDATE sessions SET end_time = ?, success = ?, notes = ? WHERE session_id = ?",
                (time.time(), 1 if success else 0, notes, session_id),
            )
            conn.commit()
        finally:
            conn.close()

    def store_memory(
        self,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        doc_id: Optional[str] = None,
    ) -> None:
        """Store a memory in the vector store."""
        if not self.vector_available:
            return

        try:
            meta = metadata or {}
            if not doc_id:
                doc_id = f"mem_{int(time.time() * 1000)}"
            self.collection.add(
                documents=[content],
                metadatas=[meta],
                ids=[doc_id],
            )
        except Exception as e:
            print(f"Warning: Failed to store memory: {e}", file=sys.stderr)

    def search_memory(self, query: str, n_results: int = 5) -> List[Dict[str, Any]]:
        """Search memory for relevant past content."""
        if not self.vector_available:
            return []

        try:
            results = self.collection.query(
                query_texts=[query],
                n_results=n_results,
            )
            docs = results.get("documents", [[]])[0]
            metas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]
            return [
                {"content": doc, "metadata": meta, "distance": dist}
                for doc, meta, dist in zip(docs, metas, distances)
            ]
        except Exception:
            return []

    def get_recent_actions(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cursor = conn.execute(
                "SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def get_session_actions(self, session_id: str) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cursor = conn.execute(
                "SELECT * FROM audit_log WHERE session_id = ? ORDER BY timestamp ASC",
                (session_id,),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def get_session_history(self, days: int = 7) -> List[Dict[str, Any]]:
        cutoff = time.time() - (days * 86400)
        conn = self._get_connection()
        try:
            cursor = conn.execute(
                "SELECT * FROM sessions WHERE start_time >= ? ORDER BY start_time DESC",
                (cutoff,),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def stats(self) -> Dict[str, Any]:
        conn = self._get_connection()
        try:
            audit_count = conn.execute("SELECT COUNT(*) as c FROM audit_log").fetchone()["c"]
            session_count = conn.execute("SELECT COUNT(*) as c FROM sessions").fetchone()["c"]
            return {
                "audit_entries": audit_count,
                "sessions": session_count,
                "vector_available": self.vector_available,
                "vector_count": self.collection.count() if self.vector_available else 0,
                "db_path": str(self.db_path),
            }
        finally:
            conn.close()
