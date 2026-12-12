"""Versioned migrations in one SQLite transaction.

This module never uses user_version (shared with other application modules)
or executescript (which may implicitly commit an existing transaction).
"""
import sqlite3

MIGRATIONS = [
    (1, (
        """CREATE TABLE research_projects (
            project_id TEXT PRIMARY KEY, data_json TEXT NOT NULL)""",
        """CREATE TABLE research_artifacts (
            artifact_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            sha256 TEXT NOT NULL, data_json TEXT NOT NULL,
            UNIQUE(project_id, artifact_id), UNIQUE(project_id, sha256))""",
        """CREATE TABLE research_papers (
            paper_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            source TEXT NOT NULL, source_id TEXT NOT NULL,
            UNIQUE(project_id, paper_id), UNIQUE(project_id, source, source_id))""",
        """CREATE TABLE research_paper_versions (
            paper_version_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            paper_id TEXT NOT NULL, version TEXT NOT NULL, artifact_id TEXT,
            data_json TEXT NOT NULL,
            UNIQUE(project_id, paper_version_id), UNIQUE(paper_id, version),
            FOREIGN KEY(project_id, paper_id) REFERENCES research_papers(project_id, paper_id),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
        """CREATE TABLE research_paper_reads (
            project_id TEXT NOT NULL, paper_version_id TEXT NOT NULL, page INTEGER NOT NULL CHECK(page > 0),
            PRIMARY KEY(project_id, paper_version_id, page),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id))""",
        """CREATE TABLE research_evidence (
            evidence_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            paper_version_id TEXT NOT NULL, page INTEGER NOT NULL CHECK(page > 0),
            quote_sha256 TEXT NOT NULL, data_json TEXT NOT NULL,
            UNIQUE(project_id, evidence_id),
            UNIQUE(project_id, paper_version_id, page, quote_sha256),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id))""",
        """CREATE TABLE research_claims (
            claim_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            data_json TEXT NOT NULL, UNIQUE(project_id, claim_id))""",
        """CREATE TABLE research_claim_evidence (
            project_id TEXT NOT NULL, claim_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
            relation TEXT NOT NULL CHECK(relation IN ('supports','refutes','background')),
            PRIMARY KEY(project_id, claim_id, evidence_id, relation),
            FOREIGN KEY(project_id, claim_id) REFERENCES research_claims(project_id, claim_id),
            FOREIGN KEY(project_id, evidence_id) REFERENCES research_evidence(project_id, evidence_id))""",
    )),
    (2, (
        """CREATE TABLE research_queries (
            query_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            created_at TEXT NOT NULL, data_json TEXT NOT NULL,
            UNIQUE(project_id, query_id))""",
        """CREATE TABLE research_search_embeddings (
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            resource TEXT NOT NULL CHECK(resource IN ('papers','evidence','claims')),
            record_id TEXT NOT NULL, model TEXT NOT NULL,
            text_sha256 TEXT NOT NULL, vector_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(project_id, resource, record_id, model))""",
        """CREATE INDEX research_queries_project_created
            ON research_queries(project_id, created_at, query_id)""",
    )),
    (3, (
        """CREATE TABLE research_method_cards (
            method_card_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            data_json TEXT NOT NULL, UNIQUE(project_id, method_card_id))""",
        """CREATE TABLE research_method_card_papers (
            project_id TEXT NOT NULL, method_card_id TEXT NOT NULL, paper_version_id TEXT NOT NULL,
            PRIMARY KEY(project_id, method_card_id, paper_version_id),
            FOREIGN KEY(project_id, method_card_id) REFERENCES research_method_cards(project_id, method_card_id),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id))""",
        """CREATE TABLE research_method_card_claims (
            project_id TEXT NOT NULL, method_card_id TEXT NOT NULL, claim_id TEXT NOT NULL,
            PRIMARY KEY(project_id, method_card_id, claim_id),
            FOREIGN KEY(project_id, method_card_id) REFERENCES research_method_cards(project_id, method_card_id),
            FOREIGN KEY(project_id, claim_id) REFERENCES research_claims(project_id, claim_id))""",
        """CREATE TABLE research_experiments (
            experiment_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            UNIQUE(project_id, experiment_id))""",
        """CREATE TABLE research_spec_revisions (
            project_id TEXT NOT NULL, experiment_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0), method_card_id TEXT,
            spec_hash TEXT NOT NULL, data_json TEXT NOT NULL,
            PRIMARY KEY(project_id, experiment_id, revision),
            FOREIGN KEY(project_id, experiment_id) REFERENCES research_experiments(project_id, experiment_id),
            FOREIGN KEY(project_id, method_card_id) REFERENCES research_method_cards(project_id, method_card_id))""",
        """CREATE TABLE research_spec_claims (
            project_id TEXT NOT NULL, experiment_id TEXT NOT NULL, revision INTEGER NOT NULL, claim_id TEXT NOT NULL,
            PRIMARY KEY(project_id, experiment_id, revision, claim_id),
            FOREIGN KEY(project_id, experiment_id, revision) REFERENCES research_spec_revisions(project_id, experiment_id, revision),
            FOREIGN KEY(project_id, claim_id) REFERENCES research_claims(project_id, claim_id))""",
        """CREATE TRIGGER research_spec_no_update BEFORE UPDATE ON research_spec_revisions
            BEGIN SELECT RAISE(ABORT, 'experiment revisions are immutable'); END""",
        """CREATE TRIGGER research_spec_no_delete BEFORE DELETE ON research_spec_revisions
            BEGIN SELECT RAISE(ABORT, 'experiment revisions are immutable'); END""",
    )),
    (4, (
        """CREATE TABLE research_step_results (
            result_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            experiment_id TEXT NOT NULL, revision INTEGER NOT NULL,
            sequence INTEGER NOT NULL CHECK(sequence > 0 AND sequence <= 1000),
            data_json TEXT NOT NULL, UNIQUE(project_id, result_id),
            UNIQUE(project_id, experiment_id, revision, sequence),
            FOREIGN KEY(project_id, experiment_id, revision)
                REFERENCES research_spec_revisions(project_id, experiment_id, revision))""",
        """CREATE TABLE research_step_artifacts (
            project_id TEXT NOT NULL, result_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
            PRIMARY KEY(project_id, result_id, artifact_id),
            FOREIGN KEY(project_id, result_id) REFERENCES research_step_results(project_id, result_id),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
        """CREATE TABLE research_step_evidence (
            project_id TEXT NOT NULL, result_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
            PRIMARY KEY(project_id, result_id, evidence_id),
            FOREIGN KEY(project_id, result_id) REFERENCES research_step_results(project_id, result_id),
            FOREIGN KEY(project_id, evidence_id) REFERENCES research_evidence(project_id, evidence_id))""",
        """CREATE TABLE research_step_claims (
            project_id TEXT NOT NULL, result_id TEXT NOT NULL, claim_id TEXT NOT NULL,
            PRIMARY KEY(project_id, result_id, claim_id),
            FOREIGN KEY(project_id, result_id) REFERENCES research_step_results(project_id, result_id),
            FOREIGN KEY(project_id, claim_id) REFERENCES research_claims(project_id, claim_id))""",
        """CREATE TRIGGER research_step_no_update BEFORE UPDATE ON research_step_results
            BEGIN SELECT RAISE(ABORT, 'research step results are immutable'); END""",
        """CREATE TRIGGER research_step_no_delete BEFORE DELETE ON research_step_results
            BEGIN SELECT RAISE(ABORT, 'research step results are immutable'); END""",
    )),
    (5, (
        """CREATE TABLE research_spec_artifacts (
            project_id TEXT NOT NULL, experiment_id TEXT NOT NULL, revision INTEGER NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('environment','data','dependency_lock')), artifact_id TEXT NOT NULL,
            PRIMARY KEY(project_id, experiment_id, revision, role, artifact_id),
            FOREIGN KEY(project_id, experiment_id, revision)
                REFERENCES research_spec_revisions(project_id, experiment_id, revision),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
    )),
    (6, (
        # The old UNIQUE constraint excluded the actual material. Rebuild the
        # table with foreign keys enabled and preserve original IDs and row order.
        """CREATE TABLE research_evidence_v6 (
            evidence_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            paper_version_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
            page INTEGER NOT NULL CHECK(page > 0),
            quote_sha256 TEXT NOT NULL, data_json TEXT NOT NULL,
            UNIQUE(project_id, evidence_id),
            UNIQUE(project_id, paper_version_id, artifact_id, page, quote_sha256),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
        # On an invalid ID or digest the LEFT JOIN yields NULL, causing the
        # NOT NULL constraint to abort the migration instead of dropping a row.
        """INSERT INTO research_evidence_v6
                (rowid, evidence_id, project_id, paper_version_id, artifact_id, page, quote_sha256, data_json)
            SELECT e.rowid, e.evidence_id, e.project_id, e.paper_version_id, a.artifact_id,
                   e.page, e.quote_sha256, e.data_json FROM research_evidence e
            LEFT JOIN research_artifacts a ON a.project_id=e.project_id
                AND a.artifact_id=json_extract(e.data_json, '$.artifact_id')
                AND a.sha256=json_extract(e.data_json, '$.artifact_sha256')""",
        # Stage only the two referencing link tables. Their original constraints
        # validate every link again when it is attached to the new table.
        "CREATE TEMP TABLE saved_claim_links AS SELECT * FROM research_claim_evidence",
        "CREATE TEMP TABLE saved_step_links AS SELECT * FROM research_step_evidence",
        "DELETE FROM research_claim_evidence",
        "DELETE FROM research_step_evidence",
        "DROP TABLE research_evidence",
        "ALTER TABLE research_evidence_v6 RENAME TO research_evidence",
        "INSERT INTO research_claim_evidence SELECT * FROM saved_claim_links",
        "INSERT INTO research_step_evidence SELECT * FROM saved_step_links",
        "DROP TABLE temp.saved_claim_links",
        "DROP TABLE temp.saved_step_links",
        "ALTER TABLE research_paper_reads RENAME TO research_unattributed_reads",
        """CREATE TABLE research_paper_reads (
            project_id TEXT NOT NULL, paper_version_id TEXT NOT NULL,
            artifact_id TEXT NOT NULL, page INTEGER NOT NULL CHECK(page > 0),
            PRIMARY KEY(project_id, paper_version_id, artifact_id, page),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
        # Creating evidence always counted as a read of its precise material.
        """INSERT INTO research_paper_reads
            SELECT DISTINCT project_id, paper_version_id, artifact_id, page FROM research_evidence""",
        # A text abstract has only one logical page. Page 1 of a promoted
        # version without evidence cannot be safely attributed to either file.
        """INSERT INTO research_paper_reads
            SELECT r.project_id, r.paper_version_id, p.artifact_id, r.page
            FROM research_unattributed_reads r
            JOIN research_paper_versions p USING(project_id, paper_version_id)
            LEFT JOIN research_artifacts a ON a.project_id=r.project_id
                AND a.artifact_id=json_extract(p.data_json, '$.abstract_artifact_id')
            WHERE p.artifact_id IS NOT NULL AND (
                json_extract(p.data_json, '$.abstract_artifact_id') IS NULL
                OR a.artifact_id=p.artifact_id
                OR (r.page>1 AND json_extract(a.data_json, '$.media_type') LIKE 'text/%'))
            ON CONFLICT(project_id, paper_version_id, artifact_id, page) DO NOTHING""",
        """DELETE FROM research_unattributed_reads WHERE (project_id, paper_version_id, page) IN (
            SELECT project_id, paper_version_id, page FROM research_paper_reads)""",
    )),
    (7, (
        """CREATE TABLE research_pdf_indexes (
            project_id TEXT NOT NULL, paper_version_id TEXT NOT NULL,
            artifact_id TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
            extraction_method TEXT NOT NULL, index_version TEXT NOT NULL,
            page_count INTEGER NOT NULL CHECK(page_count > 0),
            indexed_pages INTEGER NOT NULL CHECK(indexed_pages BETWEEN 1 AND page_count),
            chunk_count INTEGER NOT NULL CHECK(chunk_count >= indexed_pages),
            created_at TEXT NOT NULL,
            PRIMARY KEY(project_id, paper_version_id),
            UNIQUE(project_id, paper_version_id, artifact_id),
            FOREIGN KEY(project_id, paper_version_id) REFERENCES research_paper_versions(project_id, paper_version_id),
            FOREIGN KEY(project_id, artifact_id) REFERENCES research_artifacts(project_id, artifact_id))""",
        """CREATE TABLE research_pdf_chunks (
            project_id TEXT NOT NULL, paper_version_id TEXT NOT NULL,
            artifact_id TEXT NOT NULL, chunk_id TEXT NOT NULL,
            page INTEGER NOT NULL CHECK(page > 0), char_start INTEGER NOT NULL CHECK(char_start >= 0),
            char_end INTEGER NOT NULL CHECK(char_end > char_start),
            text TEXT NOT NULL CHECK(length(text) = char_end - char_start),
            PRIMARY KEY(project_id, chunk_id),
            UNIQUE(project_id, paper_version_id, page, char_start),
            FOREIGN KEY(project_id, paper_version_id, artifact_id)
                REFERENCES research_pdf_indexes(project_id, paper_version_id, artifact_id) ON DELETE CASCADE)""",
        # Expand the old SQLite CHECK constraint without discarding cached vectors.
        "ALTER TABLE research_search_embeddings RENAME TO research_search_embeddings_v6",
        """CREATE TABLE research_search_embeddings (
            project_id TEXT NOT NULL REFERENCES research_projects(project_id),
            resource TEXT NOT NULL CHECK(resource IN ('papers','evidence','claims','chunks')),
            record_id TEXT NOT NULL, model TEXT NOT NULL,
            text_sha256 TEXT NOT NULL, vector_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(project_id, resource, record_id, model))""",
        "INSERT INTO research_search_embeddings SELECT * FROM research_search_embeddings_v6",
        "DROP TABLE research_search_embeddings_v6",
    )),
]


def apply_migrations(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS research_schema_migrations (version INTEGER PRIMARY KEY)"
        )
        applied = [row[0] for row in connection.execute(
            "SELECT version FROM research_schema_migrations ORDER BY version"
        )]
        expected = [version for version, _ in MIGRATIONS]
        if applied != expected[:len(applied)]:
            raise ValueError("不支持的科研数据库迁移版本，拒绝修改")
        for version, statements in MIGRATIONS[len(applied):]:
            for statement in statements:
                connection.execute(statement)
            connection.execute("INSERT INTO research_schema_migrations VALUES (?)", (version,))
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
