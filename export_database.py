#!/usr/bin/env python3
"""
Custom database export script for Ennga Server.
Exports PostgreSQL 17 database from Prisma Postgres pool to:
  1. db_dump.sql (Complete PostgreSQL SQL dump with DDL, COPY data, sequences, indexes, and constraints)
  2. db_dump.json (JSON dump of all tables with data)
"""

import sys
import os
import json
import time
import psycopg2
from psycopg2 import sql

DEFAULT_DB_URL = "postgres://8a1a5226dc62d0c9ac909eb7e63c7ff77c7a4694ec3ab03e91d6c5ef785b6d9a:sk_Msa7DIKr7CP14uPYd2jsS@pooled.db.prisma.io:5432/postgres?sslmode=require"
try:
    from decouple import config
    DB_URL = config("DATABASE_URL", default=DEFAULT_DB_URL).strip().strip("\"'")
except Exception:
    DB_URL = os.environ.get("DATABASE_URL", DEFAULT_DB_URL).strip().strip("\"'")

SQL_FILE = "/Users/favour/kaay/ennga-server/db_dump.sql"
JSON_FILE = "/Users/favour/kaay/ennga-server/db_dump.json"


def get_connection():
    max_retries = 5
    for attempt in range(max_retries):
        try:
            conn = psycopg2.connect(DB_URL)
            conn.autocommit = True
            return conn
        except Exception as e:
            print(f"Connection attempt {attempt+1} failed: {e}. Retrying in 2s...")
            time.sleep(2)
    raise RuntimeError("Failed to connect to database after retries")


def format_type(data_type, char_len, num_prec, num_scale):
    dt = data_type.lower()
    if dt == 'character varying':
        return f"character varying({char_len})" if char_len else "character varying"
    elif dt == 'character':
        return f"character({char_len})" if char_len else "character"
    elif dt == 'numeric':
        if num_prec is not None:
            if num_scale is not None:
                return f"numeric({num_prec}, {num_scale})"
            return f"numeric({num_prec})"
        return "numeric"
    return data_type


def main():
    print(f"Connecting to database...")
    conn = get_connection()
    cur = conn.cursor()

    # 1. Fetch all base tables in schema 'public'
    cur.execute("""
        SELECT table_name 
        FROM information_schema.tables 
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
        ORDER BY table_name;
    """)
    tables = [row[0] for row in cur.fetchall()]
    print(f"Discovered {len(tables)} tables in schema 'public'.")

    # 2. Fetch all sequences
    cur.execute("""
        SELECT 
            s.sequence_name,
            s.data_type,
            s.start_value,
            s.minimum_value,
            s.maximum_value,
            s.increment,
            d.refobjid::regclass::text AS table_name,
            a.attname AS column_name
        FROM information_schema.sequences s
        JOIN pg_class c ON c.relname = s.sequence_name
        LEFT JOIN pg_depend d ON d.objid = c.oid AND d.deptype = 'a'
        LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
        WHERE s.sequence_schema = 'public'
        ORDER BY s.sequence_name;
    """)
    sequences = cur.fetchall()
    print(f"Discovered {len(sequences)} sequences.")

    # 3. Fetch sequence current values
    seq_values = {}
    for seq in sequences:
        seq_name = seq[0]
        cur.execute(f'SELECT last_value, is_called FROM public."{seq_name}";')
        seq_values[seq_name] = cur.fetchone()

    # 4. Fetch table columns
    table_columns = {}
    for tbl in tables:
        cur.execute("""
            SELECT 
                column_name, 
                data_type, 
                udt_name,
                character_maximum_length,
                numeric_precision,
                numeric_scale,
                is_nullable, 
                column_default
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position;
        """, (tbl,))
        table_columns[tbl] = cur.fetchall()

    # 5. Fetch constraints
    cur.execute("""
        SELECT 
            conname, 
            contype, 
            conrelid::regclass::text AS table_name,
            pg_get_constraintdef(oid) AS def,
            conindid
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
        ORDER BY contype, conname;
    """)
    all_constraints = cur.fetchall()

    pk_unique_constraints = [c for c in all_constraints if c[1] in ('p', 'u')]
    check_constraints = [c for c in all_constraints if c[1] == 'c']
    fk_constraints = [c for c in all_constraints if c[1] == 'f']
    constraint_index_oids = {c[4] for c in all_constraints if c[4] != 0}

    # 6. Fetch standalone indexes
    cur.execute("""
        SELECT 
            tablename, 
            indexname, 
            indexdef,
            c.oid AS index_oid
        FROM pg_indexes pi
        JOIN pg_class c ON c.relname = pi.indexname
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
        WHERE pi.schemaname = 'public'
        ORDER BY tablename, indexname;
    """)
    all_indexes = cur.fetchall()
    standalone_indexes = [idx for idx in all_indexes if idx[3] not in constraint_index_oids]

    print(f"Discovered {len(pk_unique_constraints)} PK/Unique constraints, {len(check_constraints)} check constraints, {len(fk_constraints)} FK constraints, {len(standalone_indexes)} standalone indexes.")

    # Start writing SQL Dump
    print(f"Writing SQL dump to {SQL_FILE}...")
    with open(SQL_FILE, "w", encoding="utf-8") as f:
        # Header
        f.write("--\n")
        f.write("-- PostgreSQL database dump\n")
        f.write(f"-- Source: {DB_URL.split('@')[-1]}\n")
        f.write(f"-- Date: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write("--\n\n")

        f.write("SET statement_timeout = 0;\n")
        f.write("SET lock_timeout = 0;\n")
        f.write("SET idle_in_transaction_session_timeout = 0;\n")
        f.write("SET client_encoding = 'UTF8';\n")
        f.write("SET standard_conforming_strings = on;\n")
        f.write("SET check_function_bodies = false;\n")
        f.write("SET client_min_messages = warning;\n")
        f.write("SET row_security = off;\n\n")

        f.write("CREATE SCHEMA IF NOT EXISTS public;\n\n")

        # Create Sequences
        f.write("--\n-- Name: Sequences; Type: SEQUENCE; Schema: public\n--\n\n")
        for seq in sequences:
            seq_name, dt, start, min_v, max_v, inc, tbl_name, col_name = seq
            f.write(f'CREATE SEQUENCE IF NOT EXISTS public."{seq_name}"\n')
            f.write(f"    AS {dt}\n")
            f.write(f"    START WITH {start}\n")
            f.write(f"    INCREMENT BY {inc}\n")
            f.write(f"    MINVALUE {min_v}\n")
            f.write(f"    MAXVALUE {max_v}\n")
            f.write("    CACHE 1;\n\n")

        # Create Tables
        f.write("--\n-- Name: Tables; Type: TABLE; Schema: public\n--\n\n")
        for tbl in tables:
            f.write(f'CREATE TABLE IF NOT EXISTS public."{tbl}" (\n')
            col_lines = []
            for col in table_columns[tbl]:
                col_name, dt, udt, char_len, num_prec, num_scale, is_null, col_default = col
                formatted_type = format_type(dt, char_len, num_prec, num_scale)
                line = f'    "{col_name}" {formatted_type}'
                if col_default is not None:
                    line += f" DEFAULT {col_default}"
                if is_null == 'NO':
                    line += " NOT NULL"
                col_lines.append(line)
            f.write(",\n".join(col_lines))
            f.write("\n);\n\n")

        # Set Sequence Ownership
        for seq in sequences:
            seq_name, dt, start, min_v, max_v, inc, tbl_name, col_name = seq
            if tbl_name and col_name:
                f.write(f'ALTER SEQUENCE public."{seq_name}" OWNED BY public."{tbl_name}"."{col_name}";\n')
        f.write("\n")

        # Dump Data for each table using COPY
        f.write("--\n-- Data for Tables; Type: TABLE DATA; Schema: public\n--\n\n")
        total_rows = 0
        table_row_counts = {}

        for i, tbl in enumerate(tables, 1):
            cols = [col[0] for col in table_columns[tbl]]
            cols_quoted = ", ".join(f'"{c}"' for c in cols)

            # Check row count
            cur.execute(f'SELECT count(*) FROM public."{tbl}";')
            cnt = cur.fetchone()[0]
            table_row_counts[tbl] = cnt
            total_rows += cnt

            if cnt == 0:
                print(f"[{i}/{len(tables)}] {tbl}: 0 rows (skipping COPY)")
                continue

            print(f"[{i}/{len(tables)}] {tbl}: streaming {cnt} rows...")
            f.write(f'--\n-- Data for Name: {tbl}; Type: TABLE DATA; Schema: public\n--\n\n')
            f.write(f'COPY public."{tbl}" ({cols_quoted}) FROM stdin;\n')
            f.flush()

            # Stream using copy_expert
            try:
                cur.copy_expert(f'COPY public."{tbl}" ({cols_quoted}) TO STDOUT', f)
            except Exception as e:
                print(f"Error copying {tbl}: {e}. Reconnecting...")
                conn.close()
                conn = get_connection()
                cur = conn.cursor()
                cur.copy_expert(f'COPY public."{tbl}" ({cols_quoted}) TO STDOUT', f)

            f.write("\\.\n\n")
            f.flush()

        # Set Sequence Values
        f.write("--\n-- Name: Sequence values; Type: SEQUENCE SET; Schema: public\n--\n\n")
        for seq in sequences:
            seq_name = seq[0]
            val, is_called = seq_values[seq_name]
            f.write(f"SELECT pg_catalog.setval('public.\"{seq_name}\"', {val}, {str(is_called).lower()});\n")
        f.write("\n")

        # Primary Key & Unique Constraints
        f.write("--\n-- Name: Primary Key & Unique Constraints; Schema: public\n--\n\n")
        for c in pk_unique_constraints:
            conname, contype, tbl_name, condef, _ = c
            f.write(f'ALTER TABLE ONLY public."{tbl_name}"\n')
            f.write(f'    ADD CONSTRAINT "{conname}" {condef};\n\n')

        # Check Constraints
        if check_constraints:
            f.write("--\n-- Name: Check Constraints; Schema: public\n--\n\n")
            for c in check_constraints:
                conname, contype, tbl_name, condef, _ = c
                f.write(f'ALTER TABLE ONLY public."{tbl_name}"\n')
                f.write(f'    ADD CONSTRAINT "{conname}" {condef};\n\n')

        # Standalone Indexes
        f.write("--\n-- Name: Standalone Indexes; Schema: public\n--\n\n")
        for idx in standalone_indexes:
            tbl_name, indexname, indexdef, _ = idx
            f.write(f"{indexdef};\n")
        f.write("\n")

        # Foreign Key Constraints
        f.write("--\n-- Name: Foreign Key Constraints; Schema: public\n--\n\n")
        for c in fk_constraints:
            conname, contype, tbl_name, condef, _ = c
            f.write(f'ALTER TABLE ONLY public."{tbl_name}"\n')
            f.write(f'    ADD CONSTRAINT "{conname}" {condef};\n\n')

    sql_size = os.path.getsize(SQL_FILE)
    print(f"SQL dump complete: {SQL_FILE} ({sql_size / (1024*1024):.2f} MB, {total_rows} total rows)")

    # 7. Write JSON dump
    print(f"Writing JSON dump to {JSON_FILE}...")
    json_data = {}
    for tbl, cnt in table_row_counts.items():
        if cnt == 0:
            continue
        print(f"Exporting {tbl} ({cnt} rows) to JSON...")
        try:
            cur.execute(f'SELECT json_agg(t) FROM (SELECT * FROM public."{tbl}") t;')
            row = cur.fetchone()
            json_data[tbl] = row[0] if row and row[0] else []
        except Exception as e:
            print(f"Error exporting JSON for {tbl}: {e}. Reconnecting...")
            conn.close()
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(f'SELECT json_agg(t) FROM (SELECT * FROM public."{tbl}") t;')
            row = cur.fetchone()
            json_data[tbl] = row[0] if row and row[0] else []

    with open(JSON_FILE, "w", encoding="utf-8") as jf:
        json.dump(json_data, jf, indent=2, default=str)

    json_size = os.path.getsize(JSON_FILE)
    print(f"JSON dump complete: {JSON_FILE} ({json_size / (1024*1024):.2f} MB)")

    conn.close()
    print("All exports completed successfully!")


if __name__ == "__main__":
    main()
