#!/usr/bin/env python3
"""DrawProof Stellar — one-command CLI.

Commands
--------
  python3 cli.py demo
      Run the full Stellar Testnet demo (free Friendbot accounts, 2 real draws,
      end-to-end verification) and regenerate docs/testnet-proof.json +
      docs/explorer.html.

  python3 cli.py verify --draw-id <8 hex> [--organizer G...] [--json]
      Independently verify a draw straight from Horizon Testnet.

  python3 cli.py spec
      Print the exact deterministic derivation specification (for reimplementers).

Testnet only: zero real money, zero paid services, zero mainnet transactions.
"""

from __future__ import annotations

import argparse
import json
import sys

from drawproof_stellar import core
from drawproof_stellar.chain import HORIZON_TESTNET_URL
from drawproof_stellar.demo import run_demo
from drawproof_stellar.verify import format_report, load_default_organizer, verify_from_horizon


def cmd_demo(args: argparse.Namespace) -> int:
    try:
        manifest = run_demo(
            proof_path=args.proof_path,
            explorer_path=args.explorer_path,
            horizon_url=args.horizon_url,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"DEMO FAILED: {exc}", file=sys.stderr)
        return 1
    s = manifest["summary"]
    print("")
    print("=" * 78)
    print("DrawProof Stellar — Testnet demo complete")
    print("=" * 78)
    print(f"Proof manifest : {args.proof_path}")
    print(f"Explorer page  : {args.explorer_path}")
    print(f"Accounts       : {s['testnet_accounts']} (Friendbot-funded)")
    print(f"Transactions   : {s['protocol_transactions']} real Stellar Testnet transactions")
    for key in ("happy_path", "invalid_reveal_cancelled"):
        d = manifest["draws"][key]
        v = d["verification"]
        print("")
        print(f"[{key}] draw_id={d['draw_id']} status={v['status']} final_state={v['final_state']}"
              f" txs={d['transaction_count']}")
        for t in d["transactions"]:
            print(f"  {t['event']:<6} {t['tx_hash']}  ledger={t.get('ledger')}  {t['stellar_expert_url']}")
        for w in d.get("winners") or []:
            print(f"  winner: {w}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    organizer = args.organizer or load_default_organizer(args.proof_path)
    if not organizer:
        print("ERROR: --organizer is required (could not read docs/testnet-proof.json)",
              file=sys.stderr)
        return 2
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


def cmd_spec(_args: argparse.Namespace) -> int:
    spec = {
        "protocol": core.PROTOCOL_VERSION,
        "commitment": "SHA-256(bytes.fromhex(seed_hex)) — seed_hex is 64 lowercase hex chars (32 bytes)",
        "entry_digest": "SHA-256('drawproof-stellar/v1:entry:' + draw_id + ':' + address)",
        "canonical_participants": "validate Stellar G... addresses, reject duplicates, sort ascending (ASCII)",
        "winner_derivation": (
            "pool = canonical_participants; counter = 0; "
            "for i in range(len(pool)-1, 0, -1): "
            "j = reject_sample(SHA-256('drawproof-stellar/v1:shuffle:' + draw_id + ':' + seed_hex + ':' + counter) as 256-bit BE int) % (i+1); "
            "counter += 1; swap(pool[i], pool[j]); winners = pool[:winner_count]"
        ),
        "rejection_sampling": "discard block if int >= floor(2^256 / bound) * bound",
        "result_digest": (
            "SHA-256(canonical JSON {v, draw_id, seed, participants(sorted), winner_count, winners} "
            "with sort_keys=True, separators=(',',':'))"
        ),
        "onchain_keys": {
            "COMMIT": "dp:1:<draw_id>:COMMIT:<winner_count> = commitment (64 hex)",
            "ENTRY": "dp:1:<draw_id>:ENTRY = entry_digest (64 hex) on participant account, with 0.01 XLM payment to organizer",
            "REVEAL": "dp:1:<draw_id>:REVEAL = seed_hex (64 hex)",
            "SETTLE": "dp:1:<draw_id>:SETTLE = result_digest (64 hex)",
            "CANCEL": "dp:1:<draw_id>:CANCEL = 'cancelled:<reason>'",
        },
        "memo": "dp:1:<draw_id>:<COMMIT|ENTER|REVEAL|SETTLE|CANCEL> (text memo, <= 28 bytes)",
    }
    print(json.dumps(spec, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="DrawProof Stellar — verifiable commit-reveal raffle on Stellar Testnet",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="run the full Stellar Testnet demo and write proof files")
    p_demo.add_argument("--proof-path", default="docs/testnet-proof.json")
    p_demo.add_argument("--explorer-path", default="docs/explorer.html")
    p_demo.add_argument("--horizon-url", default=HORIZON_TESTNET_URL)
    p_demo.set_defaults(func=cmd_demo)

    p_ver = sub.add_parser("verify", help="independently verify a draw from Horizon Testnet")
    p_ver.add_argument("--draw-id", required=True, help="8-char lowercase hex draw id")
    p_ver.add_argument("--organizer", default=None,
                       help="organizer public key G... (default: read from docs/testnet-proof.json)")
    p_ver.add_argument("--proof-path", default="docs/testnet-proof.json")
    p_ver.add_argument("--horizon-url", default=HORIZON_TESTNET_URL)
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=cmd_verify)

    p_spec = sub.add_parser("spec", help="print the deterministic derivation specification")
    p_spec.set_defaults(func=cmd_spec)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
