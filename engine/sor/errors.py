# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Typed outcomes. Commit returns these as status dicts; other APIs raise them."""


class SoRError(Exception):
    code = "Error"

    def __init__(self, message, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self):
        return {"status": self.code, "message": self.message, **self.details}


class Denied(SoRError):
    """Authorization failure (policy, capability, revocation, SoD, agent may not approve)."""
    code = "Denied"


class Rejected(SoRError):
    """Validation, obligation or invariant failure."""
    code = "Rejected"


class Conflicted(SoRError):
    """Intent replay on a moved base produced typed conflicts."""
    code = "Conflicted"


class Stale(SoRError):
    """Approvals no longer bind: diff or approval read-set changed."""
    code = "Stale"


class NotFound(SoRError):
    """Unknown or invisible (hidden tier) entity; deliberately indistinguishable."""
    code = "NotFound"


class InvalidRequest(SoRError):
    code = "InvalidRequest"


class PreconditionFailed(SoRError):
    """Raised inside intent execution; surfaces as Rejected (drafting) or Conflicted (replay)."""
    code = "PreconditionFailed"
