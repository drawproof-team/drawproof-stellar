"""DrawProof Stellar — test suite (pure Python, no network).

Run:  python3 -m pytest -q
"""

from __future__ import annotations

import copy

import pytest

from drawproof_stellar import core
from drawproof_stellar.verify import verify_records

# ---------------------------------------------------------------------------
# Fixed test vectors (public Stellar addresses are safe to hard-code)
# ---------------------------------------------------------------------------
SEED_A = "11" * 32
SEED_B = "22" * 32
DRAW_ID = "a1b2c3d4"
ORGANIZER = "GB6H64S2WR367YXV3VO36TCX5MWEMARDLRCSTCFZONKIJ6UHRJE42EJ6"
P1 = "GCGFAWTDSG45MNYNEHP255XYQW2AVAQTUCSQOL5LMGIN423UNRGW2IBO"
P2 = "GDAXKDLAERMR5HUSHF6BSC564IDO7LVBDIMIOFNQABJRQFELGYLLY56P"
P3 = "GAEBUPWTRM45L6BA5RPDQVOBSMKFA6HPKWSANUPEEQBWLZB6RCP4FGMX"
P4 = "GAXTXOPDP5UKVN6FB7YCPLWXJMIXSG6JWMHMDEU2DVYP5RSSMP32RF35"
P5 = "GC4M5VC6I4TYCMLMTCZDXG52YDWGYUPI4UEY4YRIQX7I4XT3QRS5QB3B"
P6 = "GCLRRN2XJJV5KQCFHYMX4MXYLCO6ZQVQY76GUAUFXKCHOPMBQTHOYDIA"
P7 = "GCQ7FTAXMKPIAKDNTHLDIDQ2YMJTBH4YZGHR7CIVQ3SYAUHFOO4MQOME"
PARTICIPANTS_3 = [P1, P2, P3]
PARTICIPANTS_5 = sorted([P3, P4, P5, P6, P7])


def make_records(
    draw_id: str = DRAW_ID,
    organizer: str = ORGANIZER,
    seed_hex: str = SEED_A,
    participants: tuple[str, ...] = (P1, P2, P3),
    winner_count: int = 1,
    commit_seed: str | None = None,
    reveal_seed: str | None = None,
    settle_digest: str | None = None,
    include_settle: bool = True,
) -> list[dict]:
    """Build a clean, valid on-chain record list for verify_draw tests."""
    commit_seed = commit_seed or seed_hex
    reveal_seed = reveal_seed or seed_hex
    commitment = core.commitment_hash(commit_seed)
    records: list[dict] = [
        {
            "type": "COMMIT",
            "source": organizer,
            "value": commitment,
            "winner_count": winner_count,
            "tx_hash": "c0" * 32,
            "ledger": 100,
        }
    ]
    for i, addr in enumerate(participants):
        records.append(
            {
                "type": "ENTER",
                "source": addr,
                "value": core.entry_digest(draw_id, addr),
                "tx_hash": f"e{i}" * 32,
                "ledger": 101 + i,
                "payment_ok": True,
                "memo_ok": True,
            }
        )
    records.append(
        {
            "type": "REVEAL",
            "source": organizer,
            "value": reveal_seed,
            "tx_hash": "a1" * 32,
            "ledger": 110,
            "memo_ok": True,
        }
    )
    if include_settle:
        if settle_digest is None:
            winners = core.derive_winners(reveal_seed, draw_id, list(participants), winner_count)
            settle_digest = core.result_digest(draw_id, reveal_seed, list(participants), winners)
        records.append(
            {
                "type": "SETTLE",
                "source": organizer,
                "value": settle_digest,
                "tx_hash": "b2" * 32,
                "ledger": 111,
                "memo_ok": True,
            }
        )
    return records


def add_cancel(records: list[dict], reason: str = "invalid_reveal") -> list[dict]:
    out = list(records)
    out.append(
        {
            "type": "CANCEL",
            "source": ORGANIZER,
            "value": f"cancelled:{reason}",
            "tx_hash": "d3" * 32,
            "ledger": 120,
            "memo_ok": True,
        }
    )
    return out


# ---------------------------------------------------------------------------
# 1. Hashing & commitment
# ---------------------------------------------------------------------------
def test_commitment_hash_known_vector():
    # SHA-256 of 32 zero bytes
    assert core.commitment_hash("00" * 32) == (
        "66687aadf862bd776c8fc18b8e9f8e20089714856ee233b3902a591d0d5f2925"
    )


def test_verify_commitment_accepts_matching_seed():
    assert core.verify_commitment(SEED_A, core.commitment_hash(SEED_A)) is True


def test_verify_commitment_rejects_tampered_seed():
    assert core.verify_commitment(SEED_B, core.commitment_hash(SEED_A)) is False


def test_verify_commitment_rejects_one_bit_flip():
    tampered = format(int(SEED_A, 16) ^ 1, "064x")
    assert tampered != SEED_A
    assert core.verify_commitment(tampered, core.commitment_hash(SEED_A)) is False


def test_verify_commitment_rejects_malformed_inputs():
    commitment = core.commitment_hash(SEED_A)
    assert core.verify_commitment("not-hex", commitment) is False
    assert core.verify_commitment(("a1" * 32).upper(), commitment) is False  # uppercase rejected
    assert core.verify_commitment("a1" * 31, commitment) is False  # too short
    assert core.verify_commitment(SEED_A, "zz" * 32) is False
    # protocol values are lowercase hex only — an uppercase commitment is rejected
    assert core.verify_commitment(SEED_A, commitment.upper()) is False


def test_commitment_hash_rejects_bad_hex():
    with pytest.raises(core.DrawProofError):
        core.commitment_hash("abc")
    with pytest.raises(core.DrawProofError):
        core.commitment_hash("GG" * 32)


def test_generate_seed_hex_format_and_uniqueness():
    seeds = {core.generate_seed_hex() for _ in range(50)}
    assert len(seeds) == 50
    for s in seeds:
        assert core.HEX64_RE.match(s)


# ---------------------------------------------------------------------------
# 2. Entry digests & canonical participant ordering
# ---------------------------------------------------------------------------
def test_entry_digest_is_deterministic_and_domain_separated():
    a = core.entry_digest(DRAW_ID, P1)
    assert a == core.entry_digest(DRAW_ID, P1)
    assert core.HEX64_RE.match(a)
    assert a != core.entry_digest(DRAW_ID, P2)
    assert a != core.entry_digest("ffffffff", P1)
    assert a != core.entry_digest("a1b2c3d5", P1)


def test_entry_digest_rejects_invalid_address():
    with pytest.raises(core.DrawProofError):
        core.entry_digest(DRAW_ID, "not-an-address")


def test_canonical_participants_sorted_and_order_independent():
    a = core.canonical_participants([P3, P1, P2])
    b = core.canonical_participants([P2, P3, P1])
    assert a == b == sorted([P1, P2, P3])


def test_canonical_participants_rejects_duplicates():
    with pytest.raises(core.DuplicateEntryError):
        core.canonical_participants([P1, P2, P1])


def test_canonical_participants_rejects_bad_address():
    with pytest.raises(core.DrawProofError):
        core.canonical_participants([P1, "SXXXsecretkeylookalike"])


# ---------------------------------------------------------------------------
# 3. Deterministic winner derivation
# ---------------------------------------------------------------------------
def test_winner_derivation_known_vector_single_winner():
    assert core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_3, 1) == [P2]


def test_winner_derivation_known_vector_multi_winner():
    assert core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 3) == [P7, P5, P4]


def test_winner_derivation_result_digest_known_vector():
    winners = [P2]
    assert core.result_digest(DRAW_ID, SEED_A, PARTICIPANTS_3, winners) == (
        "4ebf70c86459927eee7841dbb1cc6e3863cef0ccc84d1db099f5de8d4ef9d6dc"
    )


def test_winner_derivation_is_deterministic_across_calls():
    first = core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 3)
    for _ in range(20):
        assert core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 3) == first


def test_winner_derivation_independent_of_input_order():
    ordered = core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 3)
    shuffled = list(reversed(PARTICIPANTS_5))
    assert core.derive_winners(SEED_A, DRAW_ID, shuffled, 3) == ordered


def test_multi_winner_distinct_and_from_participants():
    winners = core.derive_winners(SEED_B, DRAW_ID, PARTICIPANTS_5, 3)
    assert len(winners) == 3
    assert len(set(winners)) == 3
    assert set(winners) <= set(PARTICIPANTS_5)


def test_different_seed_changes_order():
    a = core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 5)
    b = core.derive_winners(SEED_B, DRAW_ID, PARTICIPANTS_5, 5)
    assert sorted(a) == sorted(PARTICIPANTS_5)
    assert a != b


def test_different_draw_id_changes_derivation():
    a = core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_5, 3)
    b = core.derive_winners(SEED_A, "00000001", PARTICIPANTS_5, 3)
    assert a != b


def test_all_participants_can_win_across_seeds():
    seen = set()
    for i in range(60):
        seed = format(i + 1, "064x")
        seen.update(core.derive_winners(seed, DRAW_ID, PARTICIPANTS_3, 1))
    assert seen == set(PARTICIPANTS_3)


def test_winner_count_edge_cases():
    with pytest.raises(core.DrawProofError):
        core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_3, 0)
    with pytest.raises(core.DrawProofError):
        core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_3, 4)
    with pytest.raises(core.DrawProofError):
        core.derive_winners(SEED_A, DRAW_ID, [], 1)
    with pytest.raises(core.DrawProofError):
        core.derive_winners("bad-seed", DRAW_ID, PARTICIPANTS_3, 1)


def test_winner_count_all_participants_is_full_permutation():
    winners = core.derive_winners(SEED_A, DRAW_ID, PARTICIPANTS_3, 3)
    assert sorted(winners) == sorted(PARTICIPANTS_3)


def test_canonical_result_json_is_stable_and_sorted():
    winners = [P2]
    s1 = core.canonical_result_json(DRAW_ID, SEED_A, [P3, P1, P2], winners)
    s2 = core.canonical_result_json(DRAW_ID, SEED_A, [P2, P3, P1], winners)
    assert s1 == s2
    assert '"participants":[' in s1
    assert " " not in s1  # compact separators


# ---------------------------------------------------------------------------
# 4. On-chain record encoding (Stellar limits)
# ---------------------------------------------------------------------------
def test_commit_key_encodes_winner_count():
    key = core.commit_key(DRAW_ID, 3)
    assert key == f"dp:1:{DRAW_ID}:COMMIT:3"
    assert len(key.encode()) <= core.MAX_DATA_KEY_BYTES
    assert core.parse_data_key(key) == (DRAW_ID, "COMMIT", {"winner_count": 3})


def test_simple_keys_roundtrip():
    for kind, fn in (
        ("ENTRY", core.enter_key),
        ("REVEAL", core.reveal_key),
        ("SETTLE", core.settle_key),
        ("CANCEL", core.cancel_key),
    ):
        key = fn(DRAW_ID)
        assert len(key.encode()) <= core.MAX_DATA_KEY_BYTES
        assert core.parse_data_key(key) == (DRAW_ID, kind, {})


def test_parse_data_key_rejects_foreign_or_malformed_keys():
    assert core.parse_data_key("hello") is None
    assert core.parse_data_key("dp:1:zzzzzzzz:REVEAL") is None
    assert core.parse_data_key(f"dp:2:{DRAW_ID}:REVEAL") is None
    assert core.parse_data_key(f"dp:1:{DRAW_ID}:UNKNOWN") is None
    assert core.parse_data_key(f"dp:1:{DRAW_ID}:COMMIT:zero") is None


def test_values_and_memos_fit_stellar_limits():
    draws = [DRAW_ID, "ffffffff"]
    for d in draws:
        assert len(core.commitment_hash(SEED_A)) <= core.MAX_DATA_VALUE_BYTES
        for t in core.EVENT_TYPES:
            memo = core.memo_for(d, t)
            assert len(memo.encode()) <= core.MAX_MEMO_BYTES
            assert memo.startswith(f"dp:1:{d}:")
        assert len(core.cancel_value("invalid_reveal")) <= core.MAX_DATA_VALUE_BYTES


def test_check_value_rejects_oversized_value():
    with pytest.raises(core.DrawProofError):
        core.check_value("a" * 65)


def test_cancel_value_rejects_invalid_reason():
    assert core.cancel_value("invalid_reveal") == "cancelled:invalid_reveal"
    with pytest.raises(core.DrawProofError):
        core.cancel_value("Bad Reason!")
    with pytest.raises(core.DrawProofError):
        core.cancel_value("")


# ---------------------------------------------------------------------------
# 5. State machine
# ---------------------------------------------------------------------------
def new_draw_state():
    return core.DrawState(draw_id=DRAW_ID, organizer=ORGANIZER, winner_count=1)


def test_state_machine_happy_path():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    assert st.status == core.STATUS_OPEN
    for p in (P3, P1, P2):
        st.enter(p, core.entry_digest(DRAW_ID, p))
    assert st.status == core.STATUS_OPEN
    assert st.reveal(SEED_A) is True
    assert st.status == core.STATUS_REVEALED
    winners = st.settle(st.expected_result_digest())
    assert winners == [P2]
    assert st.status == core.STATUS_SETTLED
    assert st.winners == [P2]


def test_state_machine_commit_twice_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    with pytest.raises(core.InvalidTransitionError):
        st.commit(core.commitment_hash(SEED_B))


def test_state_machine_enter_before_commit_rejected():
    st = new_draw_state()
    with pytest.raises(core.InvalidTransitionError):
        st.enter(P1)


def test_state_machine_duplicate_entry_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    with pytest.raises(core.DuplicateEntryError):
        st.enter(P1)
    assert st.participants == [P1]


def test_state_machine_enter_with_wrong_entry_value_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    with pytest.raises(core.TamperError):
        st.enter(P1, entry_value=core.entry_digest(DRAW_ID, P2))
    assert st.participants == []


def test_state_machine_enter_after_reveal_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.reveal(SEED_A)
    with pytest.raises(core.InvalidTransitionError):
        st.enter(P2)


def test_state_machine_settle_before_reveal_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    with pytest.raises(core.InvalidTransitionError):
        st.settle("00" * 32)


def test_state_machine_invalid_reveal_blocks_settle():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.enter(P2)
    assert st.reveal(SEED_B) is False
    assert st.status == core.STATUS_INVALID_REVEAL
    with pytest.raises(core.InvalidRevealError):
        st.settle("00" * 32)
    assert st.status == core.STATUS_INVALID_REVEAL


def test_state_machine_invalid_reveal_can_be_cancelled():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.reveal(SEED_B)
    st.cancel("invalid_reveal")
    assert st.status == core.STATUS_CANCELLED
    assert st.cancel_reason == "invalid_reveal"


def test_state_machine_tampered_settle_digest_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.enter(P2)
    st.reveal(SEED_A)
    with pytest.raises(core.TamperError):
        st.settle("ff" * 32)
    assert st.status == core.STATUS_REVEALED
    assert st.winners == []


def test_state_machine_settle_twice_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.reveal(SEED_A)
    digest = st.expected_result_digest()
    st.settle(digest)
    with pytest.raises(core.InvalidTransitionError):
        st.settle(digest)


def test_state_machine_cancel_then_settle_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.reveal(SEED_A)
    digest = st.expected_result_digest()
    st.cancel("organizer_cancelled")
    with pytest.raises(core.InvalidTransitionError):
        st.settle(digest)


def test_state_machine_cancel_after_settle_rejected():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.enter(P1)
    st.reveal(SEED_A)
    st.settle(st.expected_result_digest())
    with pytest.raises(core.InvalidTransitionError):
        st.cancel("organizer_cancelled")


def test_state_machine_cancel_after_commit_allowed():
    st = new_draw_state()
    st.commit(core.commitment_hash(SEED_A))
    st.cancel("organizer_cancelled")
    assert st.status == core.STATUS_CANCELLED
    with pytest.raises(core.InvalidTransitionError):
        st.enter(P1)


def test_state_machine_multi_winner_flow():
    st = core.DrawState(draw_id=DRAW_ID, organizer=ORGANIZER, winner_count=3)
    st.commit(core.commitment_hash(SEED_A))
    for p in PARTICIPANTS_5:
        st.enter(p)
    st.reveal(SEED_A)
    winners = st.settle(st.expected_result_digest())
    assert winners == [P7, P5, P4]


# ---------------------------------------------------------------------------
# 6. Independent verification over on-chain records
# ---------------------------------------------------------------------------
def test_verify_valid_settled_draw_passes():
    records = make_records()
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "PASS"
    assert report.final_state == core.STATUS_SETTLED
    assert report.winners == [P2]
    assert report.participants == sorted(PARTICIPANTS_3)
    assert report.errors == []
    assert all(c.ok for c in report.checks)


def test_verify_multi_winner_settled_draw_passes():
    records = make_records(
        participants=tuple(PARTICIPANTS_5), winner_count=3
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "PASS"
    assert report.final_state == core.STATUS_SETTLED
    assert report.winners == [P7, P5, P4]


def test_verify_rejects_tampered_reveal_seed():
    """Organizer reveals a different seed than committed — verification must fail."""
    records = make_records(commit_seed=SEED_A, reveal_seed=SEED_B, include_settle=False)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "PASS"  # invalid reveal recorded, but not settled
    assert report.final_state == core.STATUS_INVALID_REVEAL
    assert not any(c.name == "reveal_matches_commitment" and c.ok for c in report.checks)


def test_verify_rejects_settle_after_tampered_reveal():
    """A SETTLE anchored on top of an invalid reveal is a protocol violation."""
    records = make_records(commit_seed=SEED_A, reveal_seed=SEED_B, include_settle=False)
    forged_digest = core.result_digest(DRAW_ID, SEED_B, list(PARTICIPANTS_3), [P2])
    records.append(
        {
            "type": "SETTLE",
            "source": ORGANIZER,
            "value": forged_digest,
            "tx_hash": "b2" * 32,
            "ledger": 111,
            "memo_ok": True,
        }
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert report.final_state != core.STATUS_SETTLED
    assert any("no_settle_after_invalid_reveal" in e for e in report.errors)


def test_verify_rejects_tampered_settle_digest():
    records = make_records(settle_digest="ff" * 32)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("settle_digest_matches_derivation" in e for e in report.errors)


def test_verify_rejects_wrong_winner_claim_in_settle():
    """Organizer settles on a winner that the deterministic derivation did not pick."""
    wrong_winners = [P1]  # derived winner is P2
    records = make_records(include_settle=False)
    wrong_digest = core.result_digest(DRAW_ID, SEED_A, list(PARTICIPANTS_3), wrong_winners)
    records.append(
        {
            "type": "SETTLE",
            "source": ORGANIZER,
            "value": wrong_digest,
            "tx_hash": "b2" * 32,
            "ledger": 111,
            "memo_ok": True,
        }
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert report.winners == []


def test_verify_rejects_missing_commitment():
    records = [r for r in make_records() if r["type"] != "COMMIT"]
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("commit_present_single" in e for e in report.errors)


def test_verify_rejects_commit_not_signed_by_organizer():
    records = make_records()
    records[0]["source"] = P1
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"


def test_verify_rejects_commit_not_first():
    records = make_records()
    records[0], records[1] = records[1], records[0]
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("commit_is_first_event" in e for e in report.errors)


def test_verify_rejects_malformed_commitment():
    records = make_records()
    records[0]["value"] = "not-a-hash"
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"


def test_verify_rejects_duplicate_entry():
    records = make_records(include_settle=False)
    dup = copy.deepcopy(records[1])
    dup["tx_hash"] = "99" * 32
    dup["ledger"] = 105
    records.insert(3, dup)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("no_duplicate_entries" in e for e in report.errors)


def test_verify_rejects_entry_digest_mismatch():
    records = make_records(include_settle=False)
    records[1]["value"] = core.entry_digest(DRAW_ID, P2)  # P1 claims P2's digest
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("enter_digest_matches_address" in e for e in report.errors)


def test_verify_rejects_entry_after_reveal():
    records = make_records(include_settle=False)
    late = {
        "type": "ENTER",
        "source": P4,
        "value": core.entry_digest(DRAW_ID, P4),
        "tx_hash": "77" * 32,
        "ledger": 115,
        "payment_ok": True,
        "memo_ok": True,
    }
    records.append(late)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("enter_before_close" in e for e in report.errors)


def test_verify_rejects_settle_before_reveal():
    records = make_records(include_settle=False)
    winners = core.derive_winners(SEED_A, DRAW_ID, list(PARTICIPANTS_3), 1)
    digest = core.result_digest(DRAW_ID, SEED_A, list(PARTICIPANTS_3), winners)
    settle = {
        "type": "SETTLE",
        "source": ORGANIZER,
        "value": digest,
        "tx_hash": "b2" * 32,
        "ledger": 109,
        "memo_ok": True,
    }
    reveal = records.pop()  # remove REVEAL
    records.append(settle)
    records.append(reveal)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("settle_after_reveal" in e for e in report.errors)


def test_verify_rejects_duplicate_reveal():
    records = make_records(include_settle=False)
    dup = copy.deepcopy(records[-1])
    dup["tx_hash"] = "88" * 32
    dup["ledger"] = 111
    records.append(dup)
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("reveal_single" in e for e in report.errors)


def test_verify_rejects_reveal_by_non_organizer():
    records = make_records(include_settle=False)
    records[-1]["source"] = P1
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("reveal_by_organizer" in e for e in report.errors)


def test_verify_rejects_event_after_settle():
    records = make_records()
    records.append(
        {
            "type": "CANCEL",
            "source": ORGANIZER,
            "value": "cancelled:organizer_cancelled",
            "tx_hash": "ee" * 32,
            "ledger": 130,
            "memo_ok": True,
        }
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("no_events_after_terminal" in e for e in report.errors)


def test_verify_cancelled_draw_without_reveal_passes():
    records = make_records(include_settle=False)
    records = records[:3]  # COMMIT + 2 ENTERs (drop REVEAL)
    records = add_cancel(records, "organizer_cancelled")
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "PASS"
    assert report.final_state == core.STATUS_CANCELLED
    assert report.winners == []
    assert report.cancel_reason == "organizer_cancelled"


def test_verify_invalid_reveal_then_cancel_passes_as_cancelled():
    records = make_records(commit_seed=SEED_A, reveal_seed=SEED_B, include_settle=False)
    records = add_cancel(records, "invalid_reveal")
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "PASS"
    assert report.final_state == core.STATUS_CANCELLED
    assert report.winners == []
    assert report.cancel_reason == "invalid_reveal"
    assert any(c.name == "reveal_matches_commitment" and not c.ok for c in report.checks)


def test_verify_rejects_cancel_by_non_organizer():
    records = make_records(include_settle=False)[:3]
    records.append(
        {
            "type": "CANCEL",
            "source": P1,
            "value": "cancelled:organizer_cancelled",
            "tx_hash": "d3" * 32,
            "ledger": 120,
            "memo_ok": True,
        }
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("cancel_by_organizer" in e for e in report.errors)


def test_verify_rejects_malformed_cancel_value():
    records = make_records(include_settle=False)[:3]
    records.append(
        {
            "type": "CANCEL",
            "source": ORGANIZER,
            "value": "cancelled",
            "tx_hash": "d3" * 32,
            "ledger": 120,
            "memo_ok": True,
        }
    )
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("cancel_value_well_formed" in e for e in report.errors)


def test_verify_rejects_empty_record_set():
    report = core.verify_draw(DRAW_ID, ORGANIZER, [])
    assert report.status == "FAIL"


def test_verify_rejects_unknown_event_type():
    records = make_records()
    records.append({"type": "AIRDROP", "source": ORGANIZER, "value": "x",
                    "tx_hash": "00" * 32, "ledger": 200})
    report = core.verify_draw(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"


def test_verify_report_to_dict_is_json_serializable():
    import json

    report = core.verify_draw(DRAW_ID, ORGANIZER, make_records())
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["status"] == "PASS"
    assert payload["winners"] == [P2]
    assert payload["participant_count"] == 3


# ---------------------------------------------------------------------------
# 7. Transport-level checks (memo + entry payment) in verify_records
# ---------------------------------------------------------------------------
def test_verify_records_passes_with_memo_and_payment():
    report = verify_records(DRAW_ID, ORGANIZER, make_records())
    assert report.status == "PASS"


def test_verify_records_rejects_enter_without_payment():
    records = make_records()
    records[1]["payment_ok"] = False
    report = verify_records(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("enter_has_entry_payment" in e for e in report.errors)


def test_verify_records_rejects_memo_mismatch():
    records = make_records()
    records[1]["memo_ok"] = False
    records[1]["memo"] = "dp:1:a1b2c3d4:REVEAL"
    report = verify_records(DRAW_ID, ORGANIZER, records)
    assert report.status == "FAIL"
    assert any("memo_matches_event" in e for e in report.errors)


# ---------------------------------------------------------------------------
# 8. End-to-end determinism: same chain records always yield the same verdict
# ---------------------------------------------------------------------------
def test_verification_is_deterministic():
    records = make_records()
    first = core.verify_draw(DRAW_ID, ORGANIZER, records).to_dict()
    for _ in range(5):
        assert core.verify_draw(DRAW_ID, ORGANIZER, records).to_dict() == first


def test_independent_recomputation_matches_settle_digest():
    """A judge with only public data recomputes exactly the anchored digest."""
    records = make_records()
    commitment = records[0]["value"]
    seed = records[-2]["value"]
    participants = [r["source"] for r in records if r["type"] == "ENTER"]
    anchored = records[-1]["value"]
    assert core.sha256_hex(bytes.fromhex(seed)) == commitment
    winners = core.derive_winners(seed, DRAW_ID, participants, 1)
    assert core.result_digest(DRAW_ID, seed, participants, winners) == anchored
    assert winners == [P2]
