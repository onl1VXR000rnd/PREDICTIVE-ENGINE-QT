"""PREDICTIVE ENGINE - paket inti engine (Fase 1: L0 Automated Data)."""

from __future__ import annotations

ENGINE_NAME = "PREDICTIVE ENGINE"
ENGINE_VERSION = "0.2.0"
PHASE = 1
SCHEMA_VERSION = "1.0.0"

# Lock lingkungan: server selalu bind loopback di port statis ini (tidak bergeser).
HOST = "127.0.0.1"
PORT = 8089

__all__ = ["ENGINE_NAME", "ENGINE_VERSION", "PHASE", "SCHEMA_VERSION", "HOST", "PORT"]
