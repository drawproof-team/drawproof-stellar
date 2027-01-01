# AGENTS.md — DrawProof Stellar (quick instructions for judges & agents)

DrawProof Stellar is a verifiable commit-reveal raffle anchored on **Stellar Testnet** with native transactions (`ManageData` + `Payment` + memo). It is **Testnet-only**: no real money, no mainnet, no API keys, no secrets needed.

## One-command setup & checks

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m pytest -q
```

Expected: `74 passed`.

## Verify the real on-chain proof (read-only, straight from Horizon Testnet)

```bash
.venv/bin/python cli.py verify --draw-id c5a8229d     # Draw A: settled, PASS, 3 participants, 1 winner
.venv/bin/python cli.py verify --draw-id 2ab83db3     # Draw B: invalid reveal -> CANCEL, PASS / CANCELLED
```

- Exit code `0` = PASS, `1` = FAIL, `2` = network/argument error.
- Add `--json` for a machine-readable report; add `--organizer G...` to verify another organizer's draw.
- The verifier only reads public Horizon data (`https://horizon-testnet.stellar.org`) and recomputes the winner from `(seed, draw_id, sorted participants, winner_count)`.

## Run a fresh end-to-end demo (writes new Testnet transactions)

```bash
.venv/bin/python cli.py demo
```

Creates 4 new Friendbot-funded accounts, executes COMMIT → ENTER ×3 → REVEAL → SETTLE (Draw A) and COMMIT → ENTER ×2 → invalid REVEAL → CANCEL (Draw B) on Stellar Testnet, verifies both from Horizon, and **rewrites** `docs/testnet-proof.json` and `docs/explorer.html` with the new run. Takes ~60 seconds and costs nothing.

Other: `.venv/bin/python cli.py spec` prints the exact deterministic derivation spec.

## Where things are

- `drawproof_stellar/core.py` — pure protocol logic (hash, state machine, deterministic winners, `verify_draw`)
- `drawproof_stellar/chain.py` — Stellar Testnet client (stellar-sdk): Friendbot + COMMIT/ENTER/REVEAL/SETTLE/CANCEL transactions
- `drawproof_stellar/verify.py` — independent Horizon verifier + report formatting
- `drawproof_stellar/demo.py` — demo runner + proof manifest + static explorer generator
- `tests/test_drawproof.py` — 74 unit tests (no network)
- `docs/testnet-proof.json` — real proof manifest (public `G...` addresses, tx hashes, ledgers, digests; no secret keys)
- `docs/explorer.html` — static explorer page
- `README.md` — problem, protocol, proof table, scope & limitations

## Rules for agents working in this repo

- **Never** use Stellar mainnet or spend real money; only Testnet + Friendbot.
- **Never** write, log or commit secret keys (`S...`) or tokens; only public `G...` addresses, tx hashes and protocol data belong in files.
- Do not change the deterministic derivation (`core.py`) without updating the vectors in `tests/test_drawproof.py` and the spec in `README.md`.
