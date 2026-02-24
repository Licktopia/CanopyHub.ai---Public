# SIP Document Analyzer

A RAG-powered document analysis tool for environmental lawyers working with State Implementation Plans (SIPs) and related EPA documents. Upload SIP documents, EPA proposals, final rules, and response-to-comments documents, then query them with natural language to get precise answers with exact page-number citations.

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/) — Python package manager
- [Node.js](https://nodejs.org/) (v18+) — for the React frontend
- An [Anthropic API key](https://console.anthropic.com/)

## Setup

### 1. Clone and configure environment

```bash
git clone <repo-url>
cd Legal-Document-Analyzer
cp .env.example .env
```

Edit `.env` and add your `ANTHROPIC_API_KEY`. All other defaults work out of the box.

### 2. Install backend dependencies

```bash
uv sync
```

This installs CPU-based PyTorch by default, which works on all platforms.

**Windows users with a CUDA GPU** (e.g. RTX 4090): do this once to get GPU-accelerated torch instead:

```bash
copy uv.toml.gpu-example uv.toml
uv sync
```

`uv.toml` is gitignored, so this only affects your local machine.

### 3. Install frontend dependencies

```bash
cd frontend && npm install
```

## Running the app

Start both servers (in separate terminals):

```bash
# Backend — http://localhost:8000
uv run uvicorn app.main:app --reload --port 8000

# Frontend — http://localhost:5173
cd frontend && npm run dev
```

## Running tests

```bash
uv run pytest
```

## Project structure

```
app/
├── main.py              # FastAPI app entry point
├── config.py            # All configuration (env vars)
├── ingestion/           # PDF parsing, chunking, embedding, storage
├── query/               # Retrieval, Claude integration, prompts
├── api/                 # REST API route handlers
└── models/              # Pydantic schemas
frontend/                # React + TypeScript UI (Vite)
data/
├── documents/           # Uploaded PDFs (gitignored)
├── chroma/              # Vector DB persistence (gitignored)
└── domain/              # Environmental law glossary and SIP structure hints
tests/                   # pytest test suite
```

## Key documents

- `PROJECT_PLAN.md` — full architecture and phased implementation plan
- `CLAUDE.md` — development conventions and design decisions
- `BUGS.md` — bug log with root causes and fixes
