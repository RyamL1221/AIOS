"""Test doubles for CI (NeurIPS Subtask 20d, part B; docs/CI.md): a
local model server that speaks Ollama's API with deterministic
embeddings and scripted LLM replies (``stub_server``), and a guard that
refuses and records every network request that would leave the machine
(``guard``)."""
