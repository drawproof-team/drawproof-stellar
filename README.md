# DrawProof Stellar

**Verifiable commit-reveal raffles on Stellar Testnet — commit before entries, reveal after, recompute the winner yourself from Horizon.** Zero trust in the organizer.

Built for **Stellar Hacks: Full Orbit** (2027-01-01). 100% free Stellar Testnet (Friendbot) — zero real money, zero mainnet transactions, zero paid services.

| | |
|---|---|
| **Live proof (Testnet)** | 11 real Stellar Testnet transactions · 4 Friendbot-funded accounts · 2 draws (1 settled, 1 cancelled after invalid reveal) |
| **Independent verifier** | `python3 cli.py verify --draw-id c5a8229d` → **PASS** straight from `horizon-testnet.stellar.org` |
| **Test suite** | **74 passed** (`python3 -m pytest -q`) |
| **Proof manifest** | [`docs/testnet-proof.json`](docs/testnet-proof.json) (public addresses, tx hashes, ledgers, digests — no secret keys) |
| **Static explorer** | [`docs/explorer.html`](docs/explorer.html) (self-contained page rendered from the proof manifest) |

---

## The problem

Online giveaways and raffles are only as fair as the organizer's spreadsheet. Participants cannot check that:

- the winner was not picked after seeing the entries,
- the entry list was not edited or padded,
- the random seed was not ground until a favorite won,
- a "mistake" in the draw was not quietly settled in someone's favour.

DrawProof's answer: **the organizer must commit to a secret seed on-chain before anyone enters, reveal it after entries close, and the winner is a pure deterministic function of public on-chain data that anyone can recompute.**

## How it works (`drawproof-stellar/v1`)

1. **COMMIT** — The organizer generates a 32-byte secret `seed` and anchors `commitment = SHA-256(seed_bytes)` on Stellar Testnet with a `manage_data` operation: key `dp:1:<draw_id>:COMMIT:<winner_count>`, value = 64-char lowercase hex commitment. Text memo: `dp:1:<draw_id>:COMMIT`.
2. **ENTER × N** — Each participant signs one transaction containing:
   - `manage_data` on their **own** account: key `dp:1:<draw_id>:ENTRY`, value `entry_digest = SHA-256("drawproof-stellar/v1:entry:" + draw_id + ":" + address)`;
   - a `payment` of `0.01 XLM` (Testnet) to the organizer as an on-chain entry receipt, with memo `dp:1:<draw_id>:ENTER`.
   One address = one entry. Duplicate addresses are rejected by the protocol/verifier.
3. **REVEAL** — After entries close, the organizer publishes the preimage: key `dp:1:<draw_id>:REVEAL`, value = `seed_hex`. Anyone checks `SHA-256(bytes.fromhex(seed_hex)) == commitment`. If it does not match, the reveal is **invalid**: the draw can never be settled, only cancelled.
4. **Winner derivation (anyone, offline, zero dependencies)** — From `(seed_hex, draw_id, sorted unique participants, winner_count)`:

   ```text
   pool = sorted(unique(participants))            # ASCII sort of G... addresses
   counter = 0
   for i from len(pool)-1 down to 1:
       j = uniform_int(0..i) from
           SHA-256("drawproof-stellar/v1:shuffle:" + draw_id + ":" + seed_hex + ":" + counter)
       counter += 1
       swap(pool[i], pool[j])
   winners = pool[:winner_count]
   ```

   `uniform_int` is SHA-256 counter mode with rejection sampling: interpret each 32-byte digest as a 256-bit big-endian integer and discard it when `value >= floor(2^256 / bound) * bound`, then take `value % bound` — no modulo bias. `counter` increments once per digest consumed.
5. **SETTLE** — The organizer anchors `result_digest = SHA-256(canonical_result_json)` under key `dp:1:<draw_id>:SETTLE`, where `canonical_result_json` is
   `json.dumps({"v":"drawproof-stellar/v1","draw_id":…,"seed":…,"participants":[sorted],"winner_count":…,"winners":[…]}, sort_keys=True, separators=(",",":"))`.
   A verifier recomputes the winners and the digest; any mismatch (wrong winner, edited list, tampered seed) is a **FAIL**.
6. **CANCEL** — A draw can be cancelled instead: key `dp:1:<draw_id>:CANCEL`, value `cancelled:<reason>` (e.g. `cancelled:invalid_reveal`). A cancelled draw pays no winner, and a SETTLE after CANCEL is rejected.

`python3 cli.py spec` prints the exact derivation spec as JSON for reimplementation in any language.

### Edge cases the verifier detects

| Case | Verifier outcome |
|---|---|
| `SHA-256(seed) != commitment` (tampered/invalid reveal) | reveal check **FAIL**; draw is `INVALID_REVEAL`; any SETTLE afterwards makes the whole draw **FAIL** |
| Invalid reveal followed by CANCEL | **PASS**, final state `CANCELLED`, no winners |
| Duplicate ENTER from the same address | **FAIL** (`no_duplicate_entries`) |
| ENTER after REVEAL / before COMMIT / COMMIT not first | **FAIL** |
| ENTER with a digest that does not match its source address | **FAIL** |
| SETTLE digest does not match deterministic derivation (forged winner) | **FAIL** |
| SETTLE before REVEAL, double REVEAL, SETTLE after CANCEL, event after terminal | **FAIL** |
| ENTER without the 0.01 XLM payment or with wrong memo | **FAIL** |

## Architecture

```text
drawproof-stellar/
├── cli.py                         # one-command CLI: demo / verify / spec
├── drawproof_stellar/
│   ├── core.py                    # pure Python: hashing, state machine, sorting, Fisher-Yates winners, verify_draw
│   ├── chain.py                   # Stellar Testnet client (stellar-sdk): Friendbot funding + COMMIT/ENTER/REVEAL/SETTLE/CANCEL txs
│   ├── verify.py                  # independent verifier: reads Horizon Testnet txs, decodes XDR, prints PASS/FAIL
│   └── demo.py                    # end-to-end Testnet demo runner + proof manifest + static explorer generator
├── tests/test_drawproof.py        # 74 unit tests (no network)
├── docs/testnet-proof.json        # real on-chain proof manifest (public G... addresses, tx hashes, ledgers, digests)
├── docs/explorer.html             # static self-contained explorer page
├── requirements.txt               # stellar-sdk==17.1.0, pytest
├── AGENTS.md                      # one-command instructions for judges / agents
└── LICENSE                        # MIT
```

- **Core is dependency-free** and deterministic — the same functions are used by the demo, the verifier and the tests.
- **The verifier trusts nothing from the organizer**: it pulls transactions from Horizon, parses `envelope_xdr`, reads the `manage_data` keys/values and memos, discovers participant ENTER transactions via the organizer's payments endpoint, then runs the pure `verify_draw`.

## How to run

Prerequisites: Python 3.10+ and internet access to `horizon-testnet.stellar.org` (only for `verify` / `demo`). No API keys, no wallet, no funds.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 1) Unit tests — 74 tests, pure Python, no network
.venv/bin/python -m pytest -q

# 2) Independently verify the real Draw A from Horizon Testnet (read-only)
.venv/bin/python cli.py verify --draw-id c5a8229d

# 3) Independently verify the cancelled / invalid-reveal Draw B
.venv/bin/python cli.py verify --draw-id 2ab83db3

# 4) Optional: run a brand-new end-to-end Testnet demo yourself.
#    Creates 4 new Friendbot-funded accounts, 2 new draws (11 txs) and
#    REWRITES docs/testnet-proof.json + docs/explorer.html with the new run.
.venv/bin/python cli.py demo
```

> `cli.py verify` defaults to the organizer public key stored in `docs/testnet-proof.json`; pass `--organizer G...` to verify any other draw. Add `--json` for a machine-readable report.

## Real Stellar Testnet proof

Network: **Stellar Testnet** (`Test SDF Network ; September 2015`) · Horizon: `https://horizon-testnet.stellar.org`
Generated: `2027-01-01T04:44:48Z` · Full manifest: [`docs/testnet-proof.json`](docs/testnet-proof.json)

### Accounts (public keys only — all funded free by Friendbot)

| Role | Public key | Explorer |
|---|---|---|
| Organizer | `GBMK75A7Z3R5SU72D7FR24VJCLHRKINTMJVXGHH5BGWHHPN6SPSEWBGW` | [stellar.expert](https://stellar.expert/explorer/testnet/account/GBMK75A7Z3R5SU72D7FR24VJCLHRKINTMJVXGHH5BGWHHPN6SPSEWBGW) |
| Participant 1 | `GAZABL3H5A45BS5HPSCFZ3BGZPBUGTNQJ3LZICDSA3KXTKMO465GKOXC` | [stellar.expert](https://stellar.expert/explorer/testnet/account/GAZABL3H5A45BS5HPSCFZ3BGZPBUGTNQJ3LZICDSA3KXTKMO465GKOXC) |
| Participant 2 | `GBYEE7QJKBGJ5XCDR4DQSTP73FMFXCVTG6CRJNF7KIE7M77J5AMGKXKS` | [stellar.expert](https://stellar.expert/explorer/testnet/account/GBYEE7QJKBGJ5XCDR4DQSTP73FMFXCVTG6CRJNF7KIE7M77J5AMGKXKS) |
| Participant 3 | `GDQKSNSGLBJZSHCTAJEAOQ625BDG274KVVSQGMLQPJBOYCFBJM25RWBP` | [stellar.expert](https://stellar.expert/explorer/testnet/account/GDQKSNSGLBJZSHCTAJEAOQ625BDG274KVVSQGMLQPJBOYCFBJM25RWBP) |

Secret keys were generated in memory with `Keypair.random()`, used to sign, and **never written to disk, git, logs or output**. Only `G...` public addresses, tx hashes and public protocol data (commitment, revealed seed, digests) appear here and in the manifest.

### Draw A — complete raffle (`draw_id = c5a8229d`, winner_count = 1) — **PASS / SETTLED**

- Commitment (on-chain, before entries): `14d5e6a5d639de729b28750d81374445dc1d55af213288549a9b4f430ae59211`
- Revealed seed (on-chain): `a3691700d7b0d691ab76e68eb740a49be7bcbdf052096fd78e44c029d632583b`
- `SHA-256(bytes.fromhex(seed))` = `14d5e6a5d639de729b28750d81374445dc1d55af213288549a9b4f430ae59211` ✔ equals commitment
- Winner (recomputed independently from Horizon data): **`GDQKSNSGLBJZSHCTAJEAOQ625BDG274KVVSQGMLQPJBOYCFBJM25RWBP`** (Participant 3)
- Result digest anchored in SETTLE: `9fd4963fdf32939949e2f9f723d4304b3d26243616170a7e49451a1c04714eb7`

| # | Event | Ledger | Created (UTC) | Transaction hash | Explorer |
|---|---|---|---|---|---|
| 1 | COMMIT | 6550995 | 2027-01-01T04:43:58Z | `ad6e2dee6a81ffd218f78fae3fc7ead4687694ec29579e23ffd884363a597fb8` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/ad6e2dee6a81ffd218f78fae3fc7ead4687694ec29579e23ffd884363a597fb8) |
| 2 | ENTER (P1) | 6550996 | 2027-01-01T04:44:03Z | `3771f3f9bbf58ddcb1926964666e6509bdf565b5a4b7af6ebac33aeb957a8194` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/3771f3f9bbf58ddcb1926964666e6509bdf565b5a4b7af6ebac33aeb957a8194) |
| 3 | ENTER (P2) | 6550997 | 2027-01-01T04:44:08Z | `38c917b83f3d3c1d0e1472e8f521409407b8618b441947cc40b545ee37e64f24` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/38c917b83f3d3c1d0e1472e8f521409407b8618b441947cc40b545ee37e64f24) |
| 4 | ENTER (P3) | 6550998 | 2027-01-01T04:44:13Z | `bf0805ee75125c88eee722930efef0752931c593cdb5816648d95c662b3bed68` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/bf0805ee75125c88eee722930efef0752931c593cdb5816648d95c662b3bed68) |
| 5 | REVEAL | 6550999 | 2027-01-01T04:44:18Z | `3a4e8234c74f79b6a2dc6eb5ecabe89ec20c24deae3d57242bf2cf0364c03269` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/3a4e8234c74f79b6a2dc6eb5ecabe89ec20c24deae3d57242bf2cf0364c03269) |
| 6 | SETTLE | 6551000 | 2027-01-01T04:44:23Z | `41b6a0cdae07429b711dac1b9aed5d28abcc0c300636c10c79c69a296cd89730` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/41b6a0cdae07429b711dac1b9aed5d28abcc0c300636c10c79c69a296cd89730) |

### Draw B — edge case: invalid reveal → cannot settle → cancelled (`draw_id = 2ab83db3`) — **PASS / CANCELLED**

The organizer intentionally reveals a **wrong** seed (`d2887c97…5daf`) whose SHA-256 (`86e430ef…c48d`) does not match the committed hash (`b3a3de9d…f384`). The verifier flags `reveal_matches_commitment` as FAIL and refuses any settlement; the organizer then cancels the draw with reason `invalid_reveal`. No winner exists.

| # | Event | Ledger | Created (UTC) | Transaction hash | Explorer |
|---|---|---|---|---|---|
| 1 | COMMIT | 6551001 | 2027-01-01T04:44:28Z | `aebacbf71a6f668ecd63476a1cf42ee87165eb95892dab41ff817af7672dc688` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/aebacbf71a6f668ecd63476a1cf42ee87165eb95892dab41ff817af7672dc688) |
| 2 | ENTER (P1) | 6551002 | 2027-01-01T04:44:33Z | `c1fd495958ac394195591a1fbeb6388e36c96f56b255497b8c455f9d5135f3ce` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/c1fd495958ac394195591a1fbeb6388e36c96f56b255497b8c455f9d5135f3ce) |
| 3 | ENTER (P2) | 6551003 | 2027-01-01T04:44:38Z | `6e89a63e1588f83cd2c87d70b0098dc74f12cefda655dbbd3e1cbd84cd39e666` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/6e89a63e1588f83cd2c87d70b0098dc74f12cefda655dbbd3e1cbd84cd39e666) |
| 4 | REVEAL (invalid) | 6551004 | 2027-01-01T04:44:43Z | `4b1d3f7687ff4db03ae77be1bed698287cf29f84eade7b4ed1f129c601399a05` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/4b1d3f7687ff4db03ae77be1bed698287cf29f84eade7b4ed1f129c601399a05) |
| 5 | CANCEL | 6551005 | 2027-01-01T04:44:48Z | `03a77052f71c1fede3a5146618c1266efc374920fdc32638d827ef5c1abfe7d8` | [stellar.expert](https://stellar.expert/explorer/testnet/tx/03a77052f71c1fede3a5146618c1266efc374920fdc32638d827ef5c1abfe7d8) |

### Verifier output (real run, straight from Horizon)

```text
$ .venv/bin/python cli.py verify --draw-id c5a8229d
DrawProof Stellar — independent verification (Horizon Testnet)
Draw ID    : c5a8229d
Organizer  : GBMK75A7Z3R5SU72D7FR24VJCLHRKINTMJVXGHH5BGWHHPN6SPSEWBGW
Horizon    : https://horizon-testnet.stellar.org
Events     : 6
   1. COMMIT ledger=6550995 src=GBMK75A7… tx=ad6e2dee6a81ffd2…
   2. ENTER  ledger=6550996 src=GAZABL3H… tx=3771f3f9bbf58ddc…
   3. ENTER  ledger=6550997 src=GBYEE7QJ… tx=38c917b83f3d3c1d…
   4. ENTER  ledger=6550998 src=GDQKSNSG… tx=bf0805ee75125c88…
   5. REVEAL ledger=6550999 src=GBMK75A7… tx=3a4e8234c74f79b6…
   6. SETTLE ledger=6551000 src=GBMK75A7… tx=41b6a0cdae07429b…

Checks:
  [PASS] known_event_types
  [PASS] commit_present_single — found 1 COMMIT record(s), need exactly 1
  [PASS] commit_by_organizer_and_well_formed — value_len=64
  [PASS] commit_is_first_event
  [PASS] reveal_matches_commitment — SHA-256(seed) == commitment
  [PASS] settle_digest_matches_derivation — on-chain SETTLE digest == SHA-256(canonical result JSON)
  [PASS] winner_in_participants — 1 winner(s) among 3 participant(s)

Final state   : SETTLED
Participants  : 3
  - GAZABL3H5A45BS5HPSCFZ3BGZPBUGTNQJ3LZICDSA3KXTKMO465GKOXC
  - GBYEE7QJKBGJ5XCDR4DQSTP73FMFXCVTG6CRJNF7KIE7M77J5AMGKXKS
  - GDQKSNSGLBJZSHCTAJEAOQ625BDG274KVVSQGMLQPJBOYCFBJM25RWBP
Winners (1):
  * GDQKSNSGLBJZSHCTAJEAOQ625BDG274KVVSQGMLQPJBOYCFBJM25RWBP
Result digest : 9fd4963fdf32939949e2f9f723d4304b3d26243616170a7e49451a1c04714eb7

RESULT: PASS — commit-reveal valid, winners recomputed independently.
```

```text
$ .venv/bin/python cli.py verify --draw-id 2ab83db3
...
  [PASS] commit_present_single
  [PASS] commit_by_organizer_and_well_formed
  [PASS] commit_is_first_event
  [FAIL] reveal_matches_commitment — revealed seed does NOT hash to the committed value
  [PASS] cancel_valid — reason=invalid_reveal

Final state   : CANCELLED
Cancel reason : invalid_reveal

RESULT: PASS — draw CANCELLED (invalid_reveal); no winner paid.
```

## Tests

```text
$ .venv/bin/python -m pytest -q
74 passed in 0.33s
```

`tests/test_drawproof.py` covers (pure Python, no network):

- commitment hashing (known vector, tampered seed, one-bit flip, malformed input), seed generation;
- entry digests and canonical participant sorting/deduplication;
- deterministic winner derivation: fixed known vectors (single and 3-of-5), order independence, determinism across calls, full-permutation and multi-winner invariants, all participants can win across seeds, edge cases;
- canonical result JSON / digest stability;
- Stellar record encoding limits (64-byte `manage_data` key/value, 28-byte memo, key roundtrip);
- state machine: valid flow, commit twice, enter before commit, duplicate entry, wrong entry digest, enter after reveal, settle before reveal, invalid reveal blocks settle, invalid reveal → cancel, tampered settle digest, settle twice, cancel → settle, cancel after settle, cancel after commit, 3-winner flow;
- `verify_draw`: valid settled draw, multi-winner draw, tampered reveal seed, settle after tampered reveal, tampered settle digest, wrong winner claimed, missing/foreign/not-first commitment, duplicate entry, entry digest mismatch, entry after reveal, settle before reveal, duplicate reveal, non-organizer reveal, event after settle, cancelled draw, invalid reveal + cancel, non-organizer cancel, malformed cancel, empty records, unknown event type, JSON serialization, determinism;
- transport checks: ENTER without payment, memo mismatch;
- independent recomputation from public data matches the anchored SETTLE digest.

## Scope & Limitations (honest)

- **Native Stellar Testnet transactions, not a Soroban smart contract.** DrawProof Stellar today anchors every state transition with native Stellar operations (`ManageData` + `Payment` + text memo) signed by the organizer or the participant. There is **no on-chain contract enforcing** state transitions: Stellar will happily include a malformed or out-of-order transaction. Enforcement lives in the **verifier**, which reconstructs the draw from Horizon and returns FAIL for any violation (duplicate entries, enter after reveal, settle after invalid reveal, tampered digest, …). A Soroban contract port that rejects invalid transitions on-chain is the natural next step — the pure rules in `drawproof_stellar/core.py` were written to be liftable into contract logic as-is.
- **Testnet only.** Accounts are funded only by Friendbot; the `0.01 XLM` entry payment is a Testnet entry receipt, not a fee or a prize. There is no prize escrow or payout in this MVP.
- **Honest operator requirement.** The organizer commits to the seed before entries, so the seed cannot be ground after seeing participants; but an organizer who never reveals simply leaves the draw unsettled/cancelled (no fake winner is possible).
- **No stake-based anti-abuse / Sybil resistance.** One person can create many Testnet accounts; the protocol guarantees one entry per address, not one entry per human.
- **`draw_id` is 32 bits** (8 hex chars) chosen at random per draw; scope verification to a specific organizer + draw_id as the CLI does. Production should use a wider id.
- **Organizer as participant is not blocked** by the verifier; a host running a draw should not enter their own raffle (or should be counted as any other address).
- **`winner_count`** is encoded in the COMMIT key (`dp:1:<draw_id>:COMMIT:<n>`); the demo uses 1, while the core and tests exercise multi-winner draws (e.g. 3-of-5) deterministically.
- **Demonstrated vs. tested.** On Testnet we executed one settled draw and one invalid-reveal → cancel draw (11 transactions). The remaining failure modes (duplicate entries, tampered settle digest, forged winner, etc.) are covered by the offline unit tests, not by extra Testnet transactions.

## Roadmap

1. Port `core.py` rules into a Soroban contract (commit/enter/reveal/settle/cancel enforced on-chain, `winner_count` and entry list stored in contract state).
2. Optional prize escrow + verifiable payout on Testnet.
3. Publish the verifier as a static web page that reads Horizon directly (the generator for `docs/explorer.html` is already included).

## License

MIT — see [LICENSE](LICENSE).
