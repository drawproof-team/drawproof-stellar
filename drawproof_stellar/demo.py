"""DrawProof Stellar — end-to-end Stellar Testnet demo runner.

Creates free Friendbot-funded Testnet accounts, executes two real draws on
Stellar Testnet and writes ``docs/testnet-proof.json`` + ``docs/explorer.html``.

  Draw A (happy path): COMMIT -> ENTER x3 -> REVEAL -> SETTLE
  Draw B (edge case):  COMMIT -> ENTER x2 -> invalid REVEAL -> CANCEL

No secret key ever leaves memory: only public G... addresses, transaction
hashes and public protocol data (commitment, revealed seed, digests) are saved.
"""

from __future__ import annotations

import html
import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import core
from .chain import (
    EXPLORER_ACCOUNT_URL,
    HORIZON_TESTNET_URL,
    NETWORK_PASSPHRASE,
    StellarTestnetClient,
    explorer_tx_url,
    horizon_tx_url,
)
from .verify import format_report, verify_from_horizon

LogFn = Callable[[str], None]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _verify_until_indexed(
    draw_id: str,
    organizer: str,
    horizon_url: str,
    expect_state: str,
    attempts: int = 12,
    delay: float = 1.5,
) -> core.VerificationReport:
    report: core.VerificationReport | None = None
    for _ in range(attempts):
        report = verify_from_horizon(draw_id, organizer, horizon_url)
        if report.status == "PASS" and report.final_state == expect_state:
            return report
        time.sleep(delay)
    assert report is not None
    return report


def _tx_entry(tx: dict[str, Any]) -> dict[str, Any]:
    """Public, secret-free description of one anchored transaction."""
    entry = {
        "event": tx["event"],
        "tx_hash": tx["tx_hash"],
        "ledger": tx.get("ledger"),
        "created_at": tx.get("created_at"),
        "horizon_url": tx.get("horizon_url", horizon_tx_url(tx["tx_hash"])),
        "stellar_expert_url": tx.get("stellar_expert_url", explorer_tx_url(tx["tx_hash"])),
        "data_key": tx.get("data_key"),
        "data_value": tx.get("data_value"),
    }
    for extra in ("participant", "payment_xlm", "reason", "winner_count"):
        if tx.get(extra) is not None:
            entry[extra] = tx[extra]
    return entry


def run_demo(
    proof_path: str | Path = "docs/testnet-proof.json",
    explorer_path: str | Path | None = "docs/explorer.html",
    horizon_url: str = HORIZON_TESTNET_URL,
    log: LogFn = print,
) -> dict[str, Any]:
    client = StellarTestnetClient(horizon_url=horizon_url)

    # ------------------------------------------------------------------
    # 1. Free Testnet accounts funded by Friendbot
    # ------------------------------------------------------------------
    log("[1/4] Creating and funding 4 accounts via Friendbot (free Stellar Testnet XLM)…")
    roles = ["organizer", "participant_1", "participant_2", "participant_3"]
    keys = {role: client.create_funded_account() for role in roles}
    accounts: dict[str, Any] = {}
    for role in roles:
        kp = keys[role]
        accounts[role] = {
            "public_key": kp.public_key,
            "role": role,
            "funded_by": "Friendbot (https://friendbot.stellar.org) — free Stellar Testnet XLM",
            "stellar_expert_url": EXPLORER_ACCOUNT_URL.format(address=kp.public_key),
        }
        log(f"      {role:<13} {kp.public_key}")

    organizer = keys["organizer"]
    participants_a = [keys["participant_1"], keys["participant_2"], keys["participant_3"]]

    # ------------------------------------------------------------------
    # 2. Draw A — happy path: COMMIT -> ENTER x3 -> REVEAL -> SETTLE
    # ------------------------------------------------------------------
    log("[2/4] Draw A (happy path): COMMIT -> ENTER x3 -> REVEAL -> SETTLE")
    draw_a = secrets.token_hex(4)
    seed_a = core.generate_seed_hex()
    commitment_a = core.commitment_hash(seed_a)
    txs_a: list[dict[str, Any]] = []

    tx = client.commit(organizer, draw_a, commitment_a, winner_count=1)
    txs_a.append(_tx_entry(tx))
    log(f"      COMMIT  {tx['tx_hash']}  ledger {tx.get('ledger')}")

    for kp in participants_a:
        tx = client.enter(kp, organizer.public_key, draw_a)
        txs_a.append(_tx_entry(tx))
        log(f"      ENTER   {tx['tx_hash']}  ledger {tx.get('ledger')}  ({kp.public_key[:10]}…)")

    tx = client.reveal(organizer, draw_a, seed_a)
    txs_a.append(_tx_entry(tx))
    log(f"      REVEAL  {tx['tx_hash']}  ledger {tx.get('ledger')}")

    addresses_a = [kp.public_key for kp in participants_a]
    winners_a = core.derive_winners(seed_a, draw_a, addresses_a, 1)
    digest_a = core.result_digest(draw_a, seed_a, addresses_a, winners_a)

    tx = client.settle(organizer, draw_a, digest_a)
    txs_a.append(_tx_entry(tx))
    log(f"      SETTLE  {tx['tx_hash']}  ledger {tx.get('ledger')}")

    log("      Independently verifying Draw A from Horizon…")
    report_a = _verify_until_indexed(draw_a, organizer.public_key, horizon_url, core.STATUS_SETTLED)
    log(f"      Draw A verification: {report_a.status} / {report_a.final_state}")
    log(f"      Winner: {winners_a[0]}")
    if not (report_a.status == "PASS" and report_a.winners == winners_a):
        raise RuntimeError(
            f"Draw A verification failed: status={report_a.status} state={report_a.final_state} "
            f"errors={report_a.errors}"
        )

    # ------------------------------------------------------------------
    # 3. Draw B — edge case: invalid reveal -> cannot settle -> CANCEL
    # ------------------------------------------------------------------
    log("[3/4] Draw B (edge case): COMMIT -> ENTER x2 -> INVALID REVEAL -> CANCEL")
    draw_b = secrets.token_hex(4)
    while draw_b == draw_a:
        draw_b = secrets.token_hex(4)
    seed_b = core.generate_seed_hex()
    commitment_b = core.commitment_hash(seed_b)
    wrong_seed_b = core.generate_seed_hex()
    while wrong_seed_b == seed_b:
        wrong_seed_b = core.generate_seed_hex()
    participants_b = [keys["participant_1"], keys["participant_2"]]
    txs_b: list[dict[str, Any]] = []

    tx = client.commit(organizer, draw_b, commitment_b, winner_count=1)
    txs_b.append(_tx_entry(tx))
    log(f"      COMMIT  {tx['tx_hash']}  ledger {tx.get('ledger')}")

    for kp in participants_b:
        tx = client.enter(kp, organizer.public_key, draw_b)
        txs_b.append(_tx_entry(tx))
        log(f"      ENTER   {tx['tx_hash']}  ledger {tx.get('ledger')}  ({kp.public_key[:10]}…)")

    tx = client.reveal(organizer, draw_b, wrong_seed_b)
    txs_b.append(_tx_entry(tx))
    txs_b[-1]["note"] = "intentional invalid reveal: seed does not hash to the commitment"
    log(f"      REVEAL  {tx['tx_hash']}  ledger {tx.get('ledger')}  (intentional wrong seed)")

    tx = client.cancel(organizer, draw_b, "invalid_reveal")
    txs_b.append(_tx_entry(tx))
    a = txs_b[-1]
    a["note"] = "draw cancelled after invalid reveal; never settled"
    log(f"      CANCEL  {tx['tx_hash']}  ledger {tx.get('ledger')}")

    log("      Independently verifying Draw B from Horizon…")
    report_b = _verify_until_indexed(draw_b, organizer.public_key, horizon_url, core.STATUS_CANCELLED)
    log(f"      Draw B verification: {report_b.status} / {report_b.final_state}")
    if not (report_b.status == "PASS" and report_b.final_state == core.STATUS_CANCELLED):
        raise RuntimeError(
            f"Draw B verification failed: status={report_b.status} state={report_b.final_state} "
            f"errors={report_b.errors}"
        )

    total_txs = len(txs_a) + len(txs_b)

    # ------------------------------------------------------------------
    # 4. Proof manifest + static explorer
    # ------------------------------------------------------------------
    log("[4/4] Writing docs/testnet-proof.json and docs/explorer.html…")
    manifest: dict[str, Any] = {
        "protocol": core.PROTOCOL_VERSION,
        "network": "Stellar Testnet",
        "network_passphrase": NETWORK_PASSPHRASE,
        "horizon_url": horizon_url,
        "generated_at_utc": _utc_now(),
        "integrity_note": (
            "This manifest contains ONLY public Stellar Testnet data: public G... addresses, "
            "transaction hashes, commitments, revealed seeds and result digests. "
            "No secret key (S...) and no GitHub token is stored or printed anywhere."
        ),
        "accounts": accounts,
        "draws": {
            "happy_path": {
                "draw_id": draw_a,
                "description": "Complete raffle: COMMIT -> ENTER x3 -> REVEAL -> SETTLE",
                "winner_count": 1,
                "commitment_sha256_of_seed": commitment_a,
                "seed_hex_revealed": seed_a,
                "participants": sorted(addresses_a),
                "winner": winners_a[0],
                "winners": winners_a,
                "result_digest": digest_a,
                "transaction_count": len(txs_a),
                "transactions": txs_a,
                "verify_command": f"python3 cli.py verify --draw-id {draw_a} "
                                  f"--organizer {organizer.public_key}",
                "verification": report_a.to_dict(),
            },
            "invalid_reveal_cancelled": {
                "draw_id": draw_b,
                "description": "Edge case: COMMIT -> ENTER x2 -> invalid REVEAL -> CANCEL",
                "winner_count": 1,
                "commitment_sha256_of_seed": commitment_b,
                "invalid_seed_hex_revealed": wrong_seed_b,
                "participants": sorted(kp.public_key for kp in participants_b),
                "winner": None,
                "winners": [],
                "result_digest": None,
                "transaction_count": len(txs_b),
                "transactions": txs_b,
                "verify_command": f"python3 cli.py verify --draw-id {draw_b} "
                                  f"--organizer {organizer.public_key}",
                "verification": report_b.to_dict(),
            },
        },
        "summary": {
            "testnet_accounts": len(roles),
            "protocol_transactions": total_txs,
            "draws": 2,
            "draws_settled": 1,
            "draws_cancelled_after_invalid_reveal": 1,
            "participants_in_happy_path": len(participants_a),
        },
    }

    proof_file = Path(proof_path)
    proof_file.parent.mkdir(parents=True, exist_ok=True)
    proof_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if explorer_path:
        exp_file = Path(explorer_path)
        exp_file.parent.mkdir(parents=True, exist_ok=True)
        exp_file.write_text(render_explorer_html(manifest), encoding="utf-8")

    return manifest


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"))


def render_explorer_html(manifest: dict[str, Any]) -> str:
    """Self-contained static explorer page (no external JS/CSS)."""
    draws = manifest["draws"]
    cards: list[str] = []
    for key, title in (
        ("happy_path", "Draw A — Complete commit-reveal raffle"),
        ("invalid_reveal_cancelled", "Draw B — Invalid reveal & cancellation"),
    ):
        d = draws[key]
        v = d["verification"]
        badge_cls = "ok" if v["status"] == "PASS" else "bad"
        winners = "<br>".join(_esc(w) for w in (d.get("winners") or [])) or "—"
        parts = [p for p in d["participants"]]
        parts_html = "<br>".join(_esc(p) for p in parts) or "—"
        rows = "".join(
            "<tr>"
            f"<td><span class='tag'>{_esc(t['event'])}</span></td>"
            f"<td>{_esc(t.get('ledger'))}</td>"
            f"<td>{_esc(t.get('created_at'))}</td>"
            f"<td class='mono'>{_esc(t['tx_hash'])}</td>"
            f"<td><a href='{_esc(t.get('stellar_expert_url'))}' target='_blank' rel='noopener'>stellar.expert ↗</a></td>"
            "</tr>"
            for t in d["transactions"]
        )
        checks = "".join(
            f"<li><span class='{'ok' if c['ok'] else 'bad'}'>{'PASS' if c['ok'] else 'FAIL'}</span> "
            f"<code>{_esc(c['name'])}</code> {_esc(c.get('detail', ''))}</li>"
            for c in v["checks"]
        )
        cards.append(f"""
<section class="card">
  <h2>{_esc(title)}</h2>
  <p class="muted">Draw ID <code>{_esc(d['draw_id'])}</code> ·
     status <span class="badge {badge_cls}">{_esc(v['status'])}</span> ·
     final state <strong>{_esc(v['final_state'])}</strong></p>
  <div class="grid">
    <div><h3>Commitment</h3><p class="mono">{_esc(d.get('commitment_sha256_of_seed'))}</p></div>
    <div><h3>Revealed seed</h3><p class="mono">{_esc(d.get('seed_hex_revealed') or d.get('invalid_seed_hex_revealed'))}</p></div>
    <div><h3>Result digest</h3><p class="mono">{_esc(d.get('result_digest'))}</p></div>
  </div>
  <div class="grid">
    <div><h3>Participants ({len(parts)})</h3><p class="mono small">{parts_html}</p></div>
    <div><h3>Winner(s)</h3><p class="mono small">{winners}</p></div>
  </div>
  <h3>On-chain transactions ({len(d['transactions'])})</h3>
  <div class="tablewrap"><table>
    <thead><tr><th>Event</th><th>Ledger</th><th>Created (UTC)</th><th>Transaction hash</th><th>Explorer</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <h3>Verification checks</h3>
  <ul class="checks">{checks}</ul>
  <p class="muted">Verify yourself: <code>{_esc(d['verify_command'])}</code></p>
</section>""")

    s = manifest["summary"]
    acct_rows = "".join(
        f"<tr><td>{_esc(role)}</td><td class='mono'>{_esc(a['public_key'])}</td>"
        f"<td><a href='{_esc(a.get('stellar_expert_url'))}' target='_blank' rel='noopener'>stellar.expert ↗</a></td></tr>"
        for role, a in manifest["accounts"].items()
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DrawProof Stellar — Testnet Explorer</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin: 0; padding: 2rem 1rem 4rem; background: #0b1020; color: #e6e9f2;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.5; }}
  main {{ max-width: 1080px; margin: 0 auto; }}
  h1 {{ margin: 0 0 .25rem; font-size: 1.9rem; }}
  h2 {{ margin-top: 0; }}
  h3 {{ margin: 1rem 0 .35rem; font-size: .95rem; color: #9fb0d0; text-transform: uppercase; letter-spacing: .04em; }}
  .muted {{ color: #8b97b3; }}
  .card {{ background: #131a30; border: 1px solid #243057; border-radius: 14px; padding: 1.4rem 1.5rem; margin: 1.5rem 0; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 1rem; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .82rem; word-break: break-all; }}
  .small {{ font-size: .78rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: .85rem; }}
  th, td {{ text-align: left; padding: .45rem .5rem; border-bottom: 1px solid #223055; vertical-align: top; }}
  .tablewrap {{ overflow-x: auto; }}
  a {{ color: #7cc4ff; }}
  code {{ background: #1b2444; padding: .1rem .35rem; border-radius: 6px; font-size: .82rem; }}
  .tag {{ background: #1e3a6b; color: #bcd6ff; padding: .12rem .5rem; border-radius: 999px; font-size: .75rem; }}
  .badge {{ padding: .1rem .55rem; border-radius: 999px; font-weight: 600; font-size: .8rem; }}
  .badge.ok, .ok {{ color: #6ee7a8; }}
  .badge.bad, .bad {{ color: #ff8b8b; }}
  .checks {{ list-style: none; padding: 0; margin: .3rem 0 0; font-size: .85rem; }}
  .checks li {{ padding: .2rem 0; }}
  .stats {{ display: flex; flex-wrap: wrap; gap: .8rem; margin: 1rem 0 0; }}
  .stat {{ background: #131a30; border: 1px solid #243057; border-radius: 12px; padding: .7rem 1rem; min-width: 130px; }}
  .stat b {{ display: block; font-size: 1.4rem; }}
  footer {{ margin-top: 2.5rem; color: #7a86a3; font-size: .8rem; }}
</style>
</head>
<body>
<main>
  <h1>DrawProof Stellar <span class="badge ok">Testnet</span></h1>
  <p class="muted">Verifiable commit-reveal raffle on <strong>Stellar Testnet</strong> · protocol <code>{_esc(manifest['protocol'])}</code> · generated {_esc(manifest['generated_at_utc'])}</p>
  <div class="stats">
    <div class="stat"><b>{s['protocol_transactions']}</b>Testnet transactions</div>
    <div class="stat"><b>{s['testnet_accounts']}</b>Friendbot accounts</div>
    <div class="stat"><b>{s['draws']}</b>Draws anchored</div>
    <div class="stat"><b>{s['draws_settled']}</b>Settled</div>
    <div class="stat"><b>{s['draws_cancelled_after_invalid_reveal']}</b>Cancelled (invalid reveal)</div>
  </div>
  {''.join(cards)}
  <section class="card">
    <h2>Accounts (public keys only)</h2>
    <div class="tablewrap"><table>
      <thead><tr><th>Role</th><th>Public key</th><th>Explorer</th></tr></thead>
      <tbody>{acct_rows}</tbody>
    </table></div>
    <p class="muted">Secret keys were generated in memory and never written to disk, git, logs, or this page.</p>
  </section>
  <footer>DrawProof Stellar · MIT License · data source: Horizon Testnet ({_esc(manifest['horizon_url'])}) · raw manifest: <code>docs/testnet-proof.json</code></footer>
</main>
</body>
</html>
"""
