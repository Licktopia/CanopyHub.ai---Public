-- Create the langfuse database for LLM tracing observability.
-- This runs only on first postgres container init (empty data volume).
-- The sip_analyzer database is created by POSTGRES_DB in docker-compose.yml.
CREATE DATABASE langfuse OWNER jlichtman;
