"""PREDICTIVE ENGINE - core package (Phase 5: L4 Decision & L5 Risk)."""

from __future__ import annotations

ENGINE_NAME = "PREDICTIVE ENGINE"
ENGINE_VERSION = "0.6.0"
PHASE = 5
SCHEMA_VERSION = "1.0.0"

# Lock lingkungan: server selalu bind loopback di port statis ini (tidak bergeser).
HOST = "127.0.0.1"
PORT = 8089

__all__ = ["ENGINE_NAME", "ENGINE_VERSION", "PHASE", "SCHEMA_VERSION", "HOST", "PORT"]
