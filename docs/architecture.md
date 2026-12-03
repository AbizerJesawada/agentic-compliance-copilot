# Architecture

## Project

Agentic Enterprise Compliance Copilot

## Purpose

The system helps companies analyze policies, contracts, SOPs, audit reports, and vendor documents using RAG and agentic AI workflows.

## High-Level Flow

See the [workflow diagram](workflow.md) for question answering and control review.

1. User uploads documents from the frontend.
2. FastAPI backend receives and stores the files.
3. Document parser extracts text from PDFs, DOCX files, TXT files, and CSV files.
4. The backend chooses a chunking strategy and indexes chunks in ChromaDB with source metadata.
5. The assistant selects question answering, risk analysis, or control discovery using keyword rules.
6. Question answering uses hybrid retrieval and a LangGraph confidence branch. Low confidence skips Gemini, and a generation failure falls back to the extractive answer.
7. Risk analysis scores retrieved evidence with rules. Its LangGraph workflow asks Gemini for a summary only when there are signals.
8. Control discovery asks Gemini for candidate controls only when retrieval found passages. Each candidate must quote text from a retrieved passage before the backend saves it for human review.
9. The frontend displays the result, source passages, and workflow status. The assistant keeps recent conversation messages in local storage on the backend.

## Framework Responsibilities

- RAG: Retrieves relevant documents before generating answers.
- LlamaIndex: Provides an optional in-memory comparison index over existing chunk files.
- LangChain: Runs task-specific prompts with a shared Gemini client. Each generation has a 60-second request timeout and up to two attempts.
- LangGraph: Orchestrates bounded, acyclic question-answering and risk-analysis workflows.
- MCP: Exposes the assistant and individual compliance operations to external MCP clients by calling FastAPI.
- FastAPI: Provides backend APIs.
- Next.js: Provides frontend user interface.
- SQLite: Stores the document registry, private conversations and risk reports, and review state. A control decision and its audit entry commit together.
- Local files: Store users, uploads, extracted text, chunks, and evaluation reports.
- ChromaDB: Persists document embeddings for semantic search. Chroma and the optional LlamaIndex embedding model initialize on first use.

All document routes require a valid bearer token. Control decisions also
require a reviewer or admin role. The policy corpus and control queue are
shared in one trusted workspace. Conversations and new risk reports are
private to accounts. Document deletion requires the uploader or an admin.
Document deletion removes matching Chroma passages before removing files
and invalidates the comparison index if it contains the document. Existing
reports, audit records, and conversation history are retained.
