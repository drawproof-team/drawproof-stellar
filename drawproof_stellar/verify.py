"""DrawProof Stellar — independent verifier.

Reads the raw Stellar Testnet transactions straight from Horizon
(https://horizon-testnet.stellar.org), reconstructs the draw, checks
that SHA-256(seed) == commitment, recomputes the winners deterministically
and compares the on-chain SETTLE digest. Nothing is trusted from the
organizer: only public Horizon data is used.

Usage:
    python3 -m drawproof_stellar.verify --draw-id <8 hex> --organizer <G...>
    python3 cli.py verify --draw-id <8 hex>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterator

from stellar_sdk import ManageData, Network, Payment, Server, TransactionEnvelope

from . import core
from .chain import (
    EXPLORER_ACCOUNT_URL,
    HORIZON_TESTNET_URL,
    NETWORK_PASSPHRASE,
    explorer_tx_url,
    horizon_tx_url,
)

PROTECTED_FIELDS = ("seed_hex",)


def _iter_collection(builder, limit: int = 200) -> Iterator[dict[str, Any]]:
    """Iterate a Horizon collection call builder with cursor pagination."""
    resp = builder.limit(limit).call()
    while True:
        records = resp.get("_embedded", {}).get("records", [])
        for rec in records:
            yield rec
        if len(records) < limit:
            return
        token = records[-1].get("paging_token")
        if not token:
            return
        resp = builder.limit(limit).cursor(token).call()


def _asset_is_native(asset: Any) -> bool:
    try:
        return asset.is_native()
    except Exception:  # noqa: BLE001
        return getattr(asset, "type", "") == "native"


def parse_tx_record(rec: dict[str, Any], draw_id: str, organizer: str) -> list[dict[str, Any]]:
    """Turn one Horizon transaction record into zero or more draw records."""
    if not rec.get("successful", True):
        return []
    try:
        env = TransactionEnvelope.from_xdr(rec["envelope_xdr"], NETWORK_PASSPHRASE)
    except Exception:  # noqa: BLE001
        return []
    tx = env.transaction
    source = tx.source.account_id
    memo_raw = getattr(tx.memo, "memo_text", None)
    if isinstance(memo_raw, (bytes, bytearray)):
        memo = bytes(memo_raw).decode("utf-8", errors="replace")
    elif isinstance(memo_raw, str):
        memo = memo_raw
    else:
        memo = ""
    prefix = f"dp:1:{draw_id}:"
    if not memo.startswith(prefix):
        return []
    tag = memo[len(prefix):]

    payment_ok: bool | None = None
    payment_xlm: str | None = None
    if tag == "ENTER":
        payment_ok = False
        for op in tx.operations:
            if isinstance(op, Payment) and _asset_is_native(op.asset):
                dest = op.destination.account_id if hasattr(op.destination, "account_id") else str(op.destination)
                if dest == organizer and float(op.amount) > 0:
                    payment_ok = True
                    payment_xlm = str(op.amount)
                    break

    out: list[dict[str, Any]] = []
    ledger = rec.get("ledger_attr") or rec.get("ledger")
    for op in tx.operations:
        if not isinstance(op, ManageData):
            continue
        parsed = core.parse_data_key(op.data_name)
        if not parsed or parsed[0] != draw_id:
            continue
        _, kind, params = parsed
        rtype = "ENTER" if kind == "ENTRY" else kind
        raw_value = op.data_value
        if raw_value is None:
            value = ""
        elif isinstance(raw_value, (bytes, bytearray)):
            value = bytes(raw_value).decode("utf-8", errors="replace")
        else:
            value = str(raw_value)
        record: dict[str, Any] = {
            "type": rtype,
            "source": source,
            "value": value,
            "tx_hash": rec.get("hash"),
            "ledger": ledger,
            "application_order": rec.get("application_order"),
            "created_at": rec.get("created_at"),
            "memo": memo,
            "memo_ok": tag == rtype,
            "data_key": op.data_name,
            "payment_ok": payment_ok if rtype == "ENTER" else None,
            "payment_xlm": payment_xlm if rtype == "ENTER" else None,
            "horizon_url": horizon_tx_url(rec.get("hash", "")),
            "stellar_expert_url": explorer_tx_url(rec.get("hash", "")),
        }
        if rtype == "COMMIT":
            record["winner_count"] = params.get("winner_count", 1)
        out.append(record)
    return out


def fetch_draw_records(
    draw_id: str,
    organizer: str,
    horizon_url: str = HORIZON_TESTNET_URL,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Fetch every transaction relevant to ``draw_id`` straight from Horizon."""
    core.validate_draw_id(draw_id)
    core.validate_address(organizer)
    server = Server(horizon_url)
    raw_txs: dict[str, dict[str, Any]] = {}

    for rec in _iter_collection(server.transactions().for_account(organizer).order("asc"), limit):
        raw_txs[rec["hash"]] = rec

    # Participant ENTER transactions are payments to the organizer; discover
    # them through the payments endpoint, then read the full transaction.
    for pay in _iter_collection(server.payments().for_account(organizer).order("asc"), limit):
        if pay.get("type") != "payment" or pay.get("to") != organizer:
            continue
        tx_hash = pay.get("transaction_hash")
        if not tx_hash or tx_hash in raw_txs:
            continue
        try:
            raw_txs[tx_hash] = server.transactions().transaction(tx_hash).call()
        except Exception:  # noqa: BLE001
            continue

    records: list[dict[str, Any]] = []
    for rec in raw_txs.values():
        records.extend(parse_tx_record(rec, draw_id, organizer))
    records.sort(
        key=lambda r: (
            r.get("ledger") or 0,
            r.get("application_order") if r.get("application_order") is not None else 0,
            r.get("tx_hash") or "",
        )
    )
    return records


def verify_from_horizon(
    draw_id: str,
    organizer: str,
    horizon_url: str = HORIZON_TESTNET_URL,
) -> core.VerificationReport:
    records = fetch_draw_records(draw_id, organizer, horizon_url)
    return verify_records(draw_id, organizer, records)


def verify_records(
    draw_id: str,
    organizer: str,
    records: list[dict[str, Any]],
) -> core.VerificationReport:
    """Run the pure verifier plus the transport-level checks (memo, payment)."""
    report = core.verify_draw(draw_id, organizer, records)
    transport_ok = True
    for rec in records:
        if rec.get("memo_ok") is False:
            transport_ok = False
            report.checks.append(core.Check(
                "memo_matches_event", False,
                f"tx {rec.get('tx_hash')} memo {rec.get('memo')!r} does not match {rec.get('type')}",
            ))
            report.errors.append(
                f"memo_matches_event: tx {rec.get('tx_hash')} memo {rec.get('memo')!r} != {rec.get('type')}"
            )
        if rec.get("type") == "ENTER" and rec.get("payment_ok") is False:
            transport_ok = False
            report.checks.append(core.Check(
                "enter_has_entry_payment", False,
                f"tx {rec.get('tx_hash')} has no XLM payment to the organizer",
            ))
            report.errors.append(
                f"enter_has_entry_payment: tx {rec.get('tx_hash')} has no XLM payment to the organizer"
            )
    if not transport_ok:
        report.status = "FAIL"
    return report


def format_report(report: core.VerificationReport, horizon_url: str = HORIZON_TESTNET_URL) -> str:
    lines: list[str] = []
    lines.append("=" * 78)
    lines.append("DrawProof Stellar — independent verification (Horizon Testnet)")
    lines.append("=" * 78)
    lines.append(f"Draw ID    : {report.draw_id}")
    lines.append(f"Organizer  : {report.organizer}")
    lines.append(f"Horizon    : {horizon_url}")
    lines.append(f"Events     : {len(report.events)}")
    for i, ev in enumerate(report.events):
        lines.append(
            f"  {i + 1:>2}. {str(ev.get('type')):<6} ledger={ev.get('ledger')} "
            f"src={str(ev.get('source'))[:8]}… tx={str(ev.get('tx_hash'))[:16]}…"
        )
    lines.append("")
    lines.append("Checks:")
    for chk in report.checks:
        mark = "PASS" if chk.ok else "FAIL"
        detail = f" — {chk.detail}" if chk.detail else ""
        lines.append(f"  [{mark}] {chk.name}{detail}")
    lines.append("")
    lines.append(f"Final state   : {report.final_state}")
    lines.append(f"Participants  : {len(report.participants)}")
    for p in report.participants:
        lines.append(f"  - {p}")
    if report.seed_hex:
        reveal_bad = any(
            c.name == "reveal_matches_commitment" and not c.ok for c in report.checks
        )
        seed_label = "Invalid seed  " if reveal_bad else "Revealed seed "
        lines.append(f"{seed_label}: {report.seed_hex}")
        lines.append(f"Commitment    : {report.commitment}")
        if core.HEX64_RE.match(report.seed_hex):
            lines.append(f"SHA-256(seed) : {core.sha256_hex(bytes.fromhex(report.seed_hex))}")
    if report.winners:
        lines.append(f"Winners ({len(report.winners)}):")
        for w in report.winners:
            lines.append(f"  * {w}")
            lines.append(f"    {EXPLORER_ACCOUNT_URL.format(address=w)}")
    if report.result_digest:
        lines.append(f"Result digest : {report.result_digest}")
    if report.cancel_reason:
        lines.append(f"Cancel reason : {report.cancel_reason}")
    lines.append("")
    verdict = "PASS" if report.status == "PASS" else "FAIL"
    if report.status == "PASS" and report.final_state == core.STATUS_SETTLED:
        lines.append(f"RESULT: {verdict} — commit-reveal valid, winners recomputed independently.")
    elif report.status == "PASS" and report.final_state == core.STATUS_CANCELLED:
        lines.append(
            f"RESULT: {verdict} — draw CANCELLED ({report.cancel_reason}); no winner paid."
        )
    else:
        lines.append(f"RESULT: {verdict} — final state {report.final_state}.")
    if report.errors:
        lines.append("Errors:")
        for e in report.errors:
            lines.append(f"  ! {e}")
    lines.append("=" * 78)
    return "\n".join(lines)


def load_default_organizer(proof_path: str | Path = "docs/testnet-proof.json") -> str | None:
    try:
        data = json.loads(Path(proof_path).read_text(encoding="utf-8"))
        return data["accounts"]["organizer"]["public_key"]
    except Exception:  # noqa: BLE001
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DrawProof Stellar independent verifier")
    parser.add_argument("--draw-id", required=True, help="8-char lowercase hex draw id")
    parser.add_argument("--organizer", default=None, help="Organizer public key (G...); "
                        "defaults to docs/testnet-proof.json")
    parser.add_argument("--horizon-url", default=HORIZON_TESTNET_URL)
    parser.add_argument("--json", action="store_true", help="print JSON report")
    args = parser.parse_args(argv)

    organizer = args.organizer or load_default_organizer()
    if not organizer:
        parser.error("--organizer is required (could not read docs/testnet-proof.json)")
    try:
        report = verify_from_horizon(args.draw_id, organizer, args.horizon_url)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not verify draw {args.draw_id}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report, args.horizon_url))
    return 0 if report.status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
