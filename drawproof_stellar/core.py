"""DrawProof Stellar — deterministic commit-reveal raffle core.

Pure Python, zero dependencies, zero network. Everything here should be
reproducible by any judge in any language from the specification in README.md.

Protocol (drawproof-stellar/v1)
-------------------------------
1. Organizer picks a 32-byte secret ``seed`` and publishes
   ``commitment = SHA-256(seed bytes)`` on Stellar Testnet (COMMIT).
2. Participants join (ENTER) with an on-chain entry digest
   ``SHA-256("drawproof-stellar/v1:entry:" + draw_id + ":" + address)``
   plus a payment carrying the draw memo. Addresses are deduplicated.
3. Organizer reveals ``seed`` as lowercase hex on-chain (REVEAL).
   Anyone checks ``SHA-256(bytes.fromhex(seed)) == commitment``.
4. Winners are derived deterministically (Fisher-Yates with SHA-256
   counter-mode rejection sampling) from ``(seed, draw_id, sorted participants,
   winner_count)`` — no trust in the organizer.
5. Organizer anchors the canonical result digest (SETTLE). Anyone recomputes
   it and compares.
6. A draw can instead be cancelled (CANCEL), including after an invalid
   reveal. An invalid reveal can never be settled.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

PROTOCOL_VERSION = "drawproof-stellar/v1"
KEY_PREFIX = "dp:1"
MEMO_PREFIX = "dp:1"

DRAW_ID_RE = re.compile(r"^[0-9a-f]{8}$")
ADDRESS_RE = re.compile(r"^G[A-Z2-7]{55}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
REASON_RE = re.compile(r"^[a-z0-9_]{1,40}$")

#: Stellar ``manage_data`` limits (bytes).
MAX_DATA_KEY_BYTES = 64
MAX_DATA_VALUE_BYTES = 64
#: Stellar text memo limit (bytes).
MAX_MEMO_BYTES = 28

EVENT_TYPES = ("COMMIT", "ENTER", "REVEAL", "SETTLE", "CANCEL")


class DrawProofError(ValueError):
    """Base error for protocol violations."""


class InvalidTransitionError(DrawProofError):
    """An action was attempted in a state that does not allow it."""


class DuplicateEntryError(DrawProofError):
    """The same address tried to enter a draw more than once."""


class InvalidRevealError(DrawProofError):
    """The revealed seed does not hash to the committed value."""


class TamperError(DrawProofError):
    """On-chain data does not match the deterministic protocol output."""


# --------------------------------------------------------------------------
# Hashing primitives
# --------------------------------------------------------------------------
def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def sha256_hex(data: bytes | str) -> str:
    """SHA-256 digest as lowercase hex. ``str`` is UTF-8 encoded."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return _sha256(data).hex()


def _require(cond: bool, exc: type[DrawProofError], message: str) -> None:
    if not cond:
        raise exc(message)


def validate_draw_id(draw_id: str) -> str:
    _require(isinstance(draw_id, str) and bool(DRAW_ID_RE.match(draw_id)),
             DrawProofError, f"draw_id must be 8 lowercase hex chars, got {draw_id!r}")
    return draw_id


def validate_address(address: str) -> str:
    _require(isinstance(address, str) and bool(ADDRESS_RE.match(address)),
             DrawProofError, f"not a valid Stellar public address: {address!r}")
    return address


def validate_hex64(value: str, what: str = "value") -> str:
    _require(isinstance(value, str) and bool(HEX64_RE.match(value)),
             DrawProofError, f"{what} must be 64 lowercase hex chars")
    return value


def generate_seed_hex() -> str:
    """Generate a fresh 32-byte secret seed as 64 lowercase hex chars."""
    return secrets.token_bytes(32).hex()


def commitment_hash(seed_hex: str) -> str:
    """``SHA-256(seed_bytes)`` as lowercase hex."""
    validate_hex64(seed_hex, "seed_hex")
    return _sha256(bytes.fromhex(seed_hex)).hex()


def verify_commitment(seed_hex: str, commitment_hex: str) -> bool:
    """True iff ``SHA-256(bytes.fromhex(seed_hex)) == commitment_hex``."""
    if not (isinstance(seed_hex, str) and HEX64_RE.match(seed_hex)):
        return False
    if not (isinstance(commitment_hex, str) and HEX64_RE.match(commitment_hex)):
        return False
    return secrets.compare_digest(commitment_hash(seed_hex), commitment_hex.lower())


def entry_digest(draw_id: str, address: str) -> str:
    """Deterministic per-participant entry proof anchored on the participant's account."""
    validate_draw_id(draw_id)
    validate_address(address)
    return sha256_hex(f"{PROTOCOL_VERSION}:entry:{draw_id}:{address}")


# --------------------------------------------------------------------------
# Participant ordering & winner derivation
# --------------------------------------------------------------------------
def canonical_participants(participants: Iterable[str]) -> list[str]:
    """Validate, reject duplicates and sort participants ascending.

    Sorting by the Stellar address string (ASCII / UTF-8 byte order, which is
    identical for base32 addresses) makes the derivation independent of the
    order in which ENTER transactions landed.
    """
    seen: set[str] = set()
    result: list[str] = []
    for address in participants:
        validate_address(address)
        if address in seen:
            raise DuplicateEntryError(f"duplicate entry for address {address}")
        seen.add(address)
        result.append(address)
    result.sort()
    return result


def _rand_below(seed_hex: str, draw_id: str, counter: int, bound: int) -> tuple[int, int]:
    """Uniform integer in ``[0, bound)`` via SHA-256 counter mode, rejection sampled."""
    _require(bound >= 1, DrawProofError, "bound must be >= 1")
    limit = ((1 << 256) // bound) * bound
    while True:
        block = _sha256(
            f"{PROTOCOL_VERSION}:shuffle:{draw_id}:{seed_hex}:{counter}".encode("utf-8")
        )
        counter += 1
        value = int.from_bytes(block, "big")
        if value < limit:
            return value % bound, counter


def derive_winners(
    seed_hex: str,
    draw_id: str,
    participants: Sequence[str],
    winner_count: int = 1,
) -> list[str]:
    """Deterministically pick ``winner_count`` distinct winners.

    Specification (drawproof-stellar/v1):
      pool = sorted(unique(participants))
      for i from len(pool)-1 down to 1:
          j = uniform integer in [0, i] from
              SHA-256("drawproof-stellar/v1:shuffle:{draw_id}:{seed}:{counter}")
          swap pool[i], pool[j]
      winners = pool[:winner_count]

    Rejection sampling: a 256-bit block is discarded when its integer value is
    >= floor(2^256 / bound) * bound, so the modulo carries no bias.
    """
    validate_hex64(seed_hex, "seed_hex")
    validate_draw_id(draw_id)
    pool = canonical_participants(participants)
    _require(isinstance(winner_count, int) and winner_count >= 1,
             DrawProofError, "winner_count must be an integer >= 1")
    _require(winner_count <= len(pool), DrawProofError,
             f"winner_count {winner_count} exceeds participant count {len(pool)}")
    counter = 0
    for i in range(len(pool) - 1, 0, -1):
        j, counter = _rand_below(seed_hex, draw_id, counter, i + 1)
        pool[i], pool[j] = pool[j], pool[i]
    return pool[:winner_count]


def canonical_result_json(
    draw_id: str,
    seed_hex: str,
    participants: Sequence[str],
    winners: Sequence[str],
) -> str:
    """Canonical, sorted-key JSON describing a settled draw."""
    validate_draw_id(draw_id)
    validate_hex64(seed_hex, "seed_hex")
    doc = {
        "v": PROTOCOL_VERSION,
        "draw_id": draw_id,
        "seed": seed_hex,
        "participants": canonical_participants(participants),
        "winner_count": len(winners),
        "winners": list(winners),
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def result_digest(
    draw_id: str,
    seed_hex: str,
    participants: Sequence[str],
    winners: Sequence[str],
) -> str:
    """SHA-256 of the canonical result JSON — the value anchored in SETTLE."""
    return sha256_hex(canonical_result_json(draw_id, seed_hex, participants, winners))


# --------------------------------------------------------------------------
# On-chain record encoding (Stellar manage_data keys / values + text memo)
# --------------------------------------------------------------------------
def commit_key(draw_id: str, winner_count: int = 1) -> str:
    validate_draw_id(draw_id)
    _require(isinstance(winner_count, int) and winner_count >= 1, DrawProofError,
             "winner_count must be >= 1")
    key = f"{KEY_PREFIX}:{draw_id}:COMMIT:{winner_count}"
    _check_key(key)
    return key


def enter_key(draw_id: str) -> str:
    return _simple_key(draw_id, "ENTRY")


def reveal_key(draw_id: str) -> str:
    return _simple_key(draw_id, "REVEAL")


def settle_key(draw_id: str) -> str:
    return _simple_key(draw_id, "SETTLE")


def cancel_key(draw_id: str) -> str:
    return _simple_key(draw_id, "CANCEL")


def _simple_key(draw_id: str, suffix: str) -> str:
    validate_draw_id(draw_id)
    key = f"{KEY_PREFIX}:{draw_id}:{suffix}"
    _check_key(key)
    return key


def _check_key(key: str) -> None:
    _require(len(key.encode("utf-8")) <= MAX_DATA_KEY_BYTES, DrawProofError,
             f"manage_data key too long ({len(key.encode())} bytes): {key}")


def check_value(value: str) -> str:
    _require(len(value.encode("utf-8")) <= MAX_DATA_VALUE_BYTES, DrawProofError,
             f"manage_data value too long ({len(value.encode())} bytes)")
    return value


def memo_for(draw_id: str, event_type: str) -> str:
    """Text memo attached to every protocol transaction (<= 28 bytes)."""
    validate_draw_id(draw_id)
    tag = "ENTER" if event_type == "ENTER" else event_type
    _require(tag in EVENT_TYPES, DrawProofError, f"unknown event type {event_type!r}")
    memo = f"{MEMO_PREFIX}:{draw_id}:{tag}"
    _require(len(memo.encode("utf-8")) <= MAX_MEMO_BYTES, DrawProofError,
             "memo text exceeds 28 bytes")
    return memo


def cancel_value(reason: str = "organizer_cancelled") -> str:
    _require(isinstance(reason, str) and bool(REASON_RE.match(reason)), DrawProofError,
             f"cancel reason must match [a-z0-9_]{{1,40}}, got {reason!r}")
    return check_value(f"cancelled:{reason}")


def parse_data_key(key: str) -> tuple[str, str, dict[str, Any]] | None:
    """Parse a manage_data key into ``(draw_id, kind, params)`` or ``None``.

    ``kind`` is one of COMMIT / ENTRY / REVEAL / SETTLE / CANCEL.
    """
    parts = key.split(":")
    if len(parts) < 4 or parts[0] != "dp" or parts[1] != "1":
        return None
    draw_id, kind = parts[2], parts[3]
    if not DRAW_ID_RE.match(draw_id):
        return None
    if kind == "COMMIT" and len(parts) == 5 and parts[4].isdigit():
        return draw_id, kind, {"winner_count": int(parts[4])}
    if kind in ("ENTRY", "REVEAL", "SETTLE", "CANCEL") and len(parts) == 4:
        return draw_id, kind, {}
    return None


# --------------------------------------------------------------------------
# Draw state machine
# --------------------------------------------------------------------------
STATUS_INIT = "INIT"
STATUS_OPEN = "OPEN"
STATUS_REVEALED = "REVEALED"
STATUS_INVALID_REVEAL = "INVALID_REVEAL"
STATUS_SETTLED = "SETTLED"
STATUS_CANCELLED = "CANCELLED"


@dataclass
class DrawState:
    """Pure in-memory state machine for a single draw."""

    draw_id: str
    organizer: str
    winner_count: int = 1
    commitment: str | None = None
    participants: list[str] = field(default_factory=list)
    seed_hex: str | None = None
    reveal_valid: bool | None = None
    winners: list[str] = field(default_factory=list)
    result_digest: str | None = None
    cancel_reason: str | None = None
    status: str = STATUS_INIT

    def __post_init__(self) -> None:
        validate_draw_id(self.draw_id)
        validate_address(self.organizer)
        _require(isinstance(self.winner_count, int) and self.winner_count >= 1,
                 DrawProofError, "winner_count must be >= 1")

    # -- transitions ------------------------------------------------------
    def commit(self, commitment_hex: str) -> None:
        if self.status != STATUS_INIT:
            raise InvalidTransitionError(f"COMMIT not allowed in state {self.status}")
        validate_hex64(commitment_hex, "commitment")
        self.commitment = commitment_hex
        self.status = STATUS_OPEN

    def enter(self, address: str, entry_value: str | None = None) -> None:
        if self.status != STATUS_OPEN:
            raise InvalidTransitionError(f"ENTER not allowed in state {self.status}")
        validate_address(address)
        if address in self.participants:
            raise DuplicateEntryError(f"address {address} already entered draw {self.draw_id}")
        if entry_value is not None and entry_value != entry_digest(self.draw_id, address):
            raise TamperError("entry digest does not match the participant address")
        self.participants.append(address)

    def reveal(self, seed_hex: str) -> bool:
        """Reveal the seed. Returns True if it matches the commitment.

        An invalid reveal moves the draw to INVALID_REVEAL (it is recorded
        on-chain, but it can never be settled — only cancelled).
        """
        if self.status != STATUS_OPEN:
            raise InvalidTransitionError(f"REVEAL not allowed in state {self.status}")
        validate_hex64(seed_hex, "seed_hex")
        self.seed_hex = seed_hex
        self.reveal_valid = verify_commitment(seed_hex, self.commitment or "")
        self.status = STATUS_REVEALED if self.reveal_valid else STATUS_INVALID_REVEAL
        return self.reveal_valid

    def expected_winners(self) -> list[str]:
        if self.status not in (STATUS_REVEALED, STATUS_SETTLED):
            raise InvalidRevealError("no valid reveal — winners cannot be derived")
        assert self.seed_hex is not None
        return derive_winners(self.seed_hex, self.draw_id, self.participants, self.winner_count)

    def expected_result_digest(self) -> str:
        winners = self.expected_winners()
        assert self.seed_hex is not None
        return result_digest(self.draw_id, self.seed_hex, self.participants, winners)

    def settle(self, digest: str) -> list[str]:
        if self.status == STATUS_INVALID_REVEAL:
            raise InvalidRevealError("cannot settle: the revealed seed does not match the commitment")
        if self.status == STATUS_CANCELLED:
            raise InvalidTransitionError("cannot settle a cancelled draw")
        if self.status != STATUS_REVEALED:
            raise InvalidTransitionError(f"SETTLE not allowed in state {self.status}")
        validate_hex64(digest, "result digest")
        winners = self.expected_winners()
        expected = result_digest(self.draw_id, self.seed_hex or "", self.participants, winners)
        if digest != expected:
            raise TamperError("settled result digest does not match deterministic derivation")
        self.winners = winners
        self.result_digest = digest
        self.status = STATUS_SETTLED
        return list(winners)

    def cancel(self, reason: str = "organizer_cancelled") -> None:
        if self.status not in (STATUS_OPEN, STATUS_REVEALED, STATUS_INVALID_REVEAL):
            raise InvalidTransitionError(f"CANCEL not allowed in state {self.status}")
        _require(isinstance(reason, str) and bool(REASON_RE.match(reason)), DrawProofError,
                 "invalid cancel reason")
        self.cancel_reason = reason
        self.status = STATUS_CANCELLED

    @property
    def sorted_participants(self) -> list[str]:
        return sorted(self.participants)


# --------------------------------------------------------------------------
# Independent verification over normalized on-chain records
# --------------------------------------------------------------------------
@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


@dataclass
class VerificationReport:
    draw_id: str
    organizer: str
    status: str  # "PASS" or "FAIL"
    final_state: str
    participants: list[str] = field(default_factory=list)
    winners: list[str] = field(default_factory=list)
    seed_hex: str | None = None
    commitment: str | None = None
    result_digest: str | None = None
    cancel_reason: str | None = None
    checks: list[Check] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "PASS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "draw_id": self.draw_id,
            "organizer": self.organizer,
            "status": self.status,
            "final_state": self.final_state,
            "participants": self.participants,
            "participant_count": len(self.participants),
            "winners": self.winners,
            "seed_hex": self.seed_hex,
            "commitment": self.commitment,
            "result_digest": self.result_digest,
            "cancel_reason": self.cancel_reason,
            "checks": [c.to_dict() for c in self.checks],
            "errors": self.errors,
            "events": self.events,
        }


def verify_draw(
    draw_id: str,
    organizer: str,
    records: Sequence[Mapping[str, Any]],
) -> VerificationReport:
    """Verify a draw from normalized on-chain records.

    Each record is a mapping with at least:
      ``type``   : COMMIT | ENTER | REVEAL | SETTLE | CANCEL
      ``source`` : transaction source account (G...)
      ``value``  : decoded manage_data value (UTF-8 string)
    and optionally ``tx_hash``, ``ledger``, ``created_at``, ``position``.

    Records must be in ledger order (oldest first), as Horizon returns them.
    """
    validate_draw_id(draw_id)
    validate_address(organizer)
    report = VerificationReport(draw_id=draw_id, organizer=organizer,
                                status="PASS", final_state=STATUS_INIT)

    def add_check(name: str, ok: bool, detail: str = "", fatal: bool = True) -> bool:
        report.checks.append(Check(name, ok, detail))
        if not ok and fatal:
            report.errors.append(f"{name}: {detail}")
        return ok

    # --- split & structural checks ---------------------------------------
    typed: list[Mapping[str, Any]] = list(records)
    events_summary = [
        {
            "type": r.get("type"),
            "source": r.get("source"),
            "value": r.get("value"),
            "tx_hash": r.get("tx_hash"),
            "ledger": r.get("ledger"),
            "created_at": r.get("created_at"),
        }
        for r in typed
    ]
    report.events = events_summary

    commits = [i for i, r in enumerate(typed) if r.get("type") == "COMMIT"]
    enters = [i for i, r in enumerate(typed) if r.get("type") == "ENTER"]
    reveals = [i for i, r in enumerate(typed) if r.get("type") == "REVEAL"]
    settles = [i for i, r in enumerate(typed) if r.get("type") == "SETTLE"]
    cancels = [i for i, r in enumerate(typed) if r.get("type") == "CANCEL"]
    unknown = [r for r in typed if r.get("type") not in EVENT_TYPES]

    add_check("known_event_types", not unknown,
              "" if not unknown else f"{len(unknown)} unknown record type(s)")
    if not add_check("commit_present_single", len(commits) == 1,
                     f"found {len(commits)} COMMIT record(s), need exactly 1"):
        report.status = "FAIL"
        return report

    commit_idx = commits[0]
    commit_rec = typed[commit_idx]
    commit_ok = commit_rec.get("source") == organizer
    commitment = str(commit_rec.get("value", ""))
    commit_ok = commit_ok and bool(HEX64_RE.match(commitment))
    add_check("commit_by_organizer_and_well_formed", commit_ok,
              f"source={commit_rec.get('source')} value_len={len(commitment)}")
    if not commit_ok:
        report.status = "FAIL"
        return report
    report.commitment = commitment
    winner_count_raw = commit_rec.get("winner_count")
    winner_count = int(winner_count_raw) if winner_count_raw else 1

    add_check("commit_is_first_event", commit_idx == 0,
              "" if commit_idx == 0 else f"COMMIT is event #{commit_idx}, not first")

    # --- sequential walk ---------------------------------------------------
    state = DrawState(draw_id=draw_id, organizer=organizer, winner_count=winner_count)
    state.commitment = commitment
    state.status = STATUS_OPEN
    valid = True
    terminal_idx: int | None = None
    commit_ts_ok = True

    def fail(name: str, detail: str) -> None:
        nonlocal valid
        valid = False
        add_check(name, False, detail)

    for i, rec in enumerate(typed):
        rtype = rec.get("type")
        if i == commit_idx:
            continue
        if terminal_idx is not None:
            fail("no_events_after_terminal",
                 f"{rtype} at event #{i} appeared after draw already ended at event #{terminal_idx}")
            continue
        source = rec.get("source")
        value = rec.get("value")

        if rtype == "ENTER":
            if state.status != STATUS_OPEN:
                fail("enter_before_close", f"ENTER at event #{i} in state {state.status}")
                continue
            if not isinstance(value, str) or not HEX64_RE.match(value):
                fail("enter_value_well_formed", f"ENTER at event #{i} has malformed value")
                continue
            expected_entry = entry_digest(draw_id, str(source))
            if value != expected_entry:
                fail("enter_digest_matches_address",
                     f"ENTER at event #{i} digest does not match source {source}")
                continue
            try:
                state.enter(str(source), value)
            except DuplicateEntryError as exc:
                fail("no_duplicate_entries", f"event #{i}: {exc}")
            except DrawProofError as exc:
                fail("enter_valid", f"event #{i}: {exc}")

        elif rtype == "REVEAL":
            if reveals[0] != i:
                fail("reveal_single", f"duplicate REVEAL at event #{i}")
                continue
            if source != organizer:
                fail("reveal_by_organizer", f"REVEAL at event #{i} signed by {source}")
                continue
            if state.status != STATUS_OPEN:
                fail("reveal_after_commit", f"REVEAL at event #{i} in state {state.status}")
                continue
            if not isinstance(value, str) or not HEX64_RE.match(value):
                fail("reveal_value_well_formed", f"REVEAL at event #{i} is not 64 hex chars")
                continue
            matched = state.reveal(value)
            report.seed_hex = value
            # An invalid reveal is an expected, handled outcome: it is recorded
            # as a failed check but only blocks SETTLE, never by itself fails
            # the integrity verdict (the draw simply cannot be settled).
            add_check("reveal_matches_commitment", matched,
                      "SHA-256(seed) == commitment" if matched
                      else "revealed seed does NOT hash to the committed value", fatal=False)

        elif rtype == "SETTLE":
            if settles[0] != i:
                fail("settle_single", f"duplicate SETTLE at event #{i}")
                continue
            if source != organizer:
                fail("settle_by_organizer", f"SETTLE at event #{i} signed by {source}")
                continue
            if state.status == STATUS_INVALID_REVEAL:
                fail("no_settle_after_invalid_reveal",
                     f"SETTLE at event #{i} attempted after an invalid reveal")
                continue
            if state.status == STATUS_CANCELLED:
                fail("no_settle_after_cancel", f"SETTLE at event #{i} after CANCEL")
                continue
            if state.status != STATUS_REVEALED:
                fail("settle_after_reveal", f"SETTLE at event #{i} in state {state.status}")
                continue
            if not isinstance(value, str) or not HEX64_RE.match(value):
                fail("settle_value_well_formed", f"SETTLE at event #{i} is not 64 hex chars")
                continue
            try:
                state.settle(value)
                report.winners = list(state.winners)
                report.result_digest = value
                add_check("settle_digest_matches_derivation", True,
                          "on-chain SETTLE digest == SHA-256(canonical result JSON)")
                terminal_idx = i
            except InvalidRevealError as exc:
                fail("no_settle_after_invalid_reveal", f"event #{i}: {exc}")
            except TamperError as exc:
                fail("settle_digest_matches_derivation", f"event #{i}: {exc}")
            except DrawProofError as exc:
                fail("settle_valid", f"event #{i}: {exc}")

        elif rtype == "CANCEL":
            if cancels[0] != i:
                fail("cancel_single", f"duplicate CANCEL at event #{i}")
                continue
            if source != organizer:
                fail("cancel_by_organizer", f"CANCEL at event #{i} signed by {source}")
                continue
            if not isinstance(value, str) or not value.startswith("cancelled:"):
                fail("cancel_value_well_formed", f"CANCEL at event #{i} has malformed value")
                continue
            reason = value[len("cancelled:"):]
            try:
                state.cancel(reason)
                report.cancel_reason = reason
                add_check("cancel_valid", True, f"reason={reason}")
                terminal_idx = i
            except DrawProofError as exc:
                fail("cancel_valid", f"event #{i}: {exc}")

        else:
            fail("known_event_types", f"unknown record type {rtype!r} at event #{i}")

    if typed and typed[-1].get("type") == "CANCEL" and report.cancel_reason is None:
        pass  # failure already recorded

    report.final_state = state.status
    report.participants = sorted(state.participants)
    if state.status == STATUS_SETTLED:
        add_check("winner_in_participants",
                  all(w in state.participants for w in report.winners),
                  f"{len(report.winners)} winner(s) among {len(state.participants)} participant(s)")
    if state.status == STATUS_INVALID_REVEAL and terminal_idx is None:
        add_check("invalid_reveal_not_settled", True,
                  "invalid reveal recorded; draw not settled and awaits CANCEL")

    report.status = "PASS" if (valid and not report.errors) else "FAIL"
    return report
