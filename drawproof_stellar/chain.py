"""DrawProof Stellar — Stellar Testnet anchoring client (stellar-sdk).

Every protocol action is a real, signed Stellar Testnet transaction:

  COMMIT  organizer  manage_data(dp:1:<draw>:COMMIT:<winners> = sha256(seed)) + memo
  ENTER   participant manage_data(dp:1:<draw>:ENTRY = entry_digest) + payment 0.01 XLM
          to the organizer (with memo dp:1:<draw>:ENTER)
  REVEAL  organizer  manage_data(dp:1:<draw>:REVEAL = seed hex) + memo
  SETTLE  organizer  manage_data(dp:1:<draw>:SETTLE = result digest) + memo
  CANCEL  organizer  manage_data(dp:1:<draw>:CANCEL = "cancelled:<reason>") + memo

Testnet only. Accounts are created with Keypair.random() and funded for free
by Friendbot (https://friendbot.stellar.org). Secret seeds never leave memory
and are never printed, logged, or written to disk by this module.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any

from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder

from . import core

HORIZON_TESTNET_URL = "https://horizon-testnet.stellar.org"
FRIENDBOT_URL = "https://friendbot.stellar.org"
NETWORK_PASSPHRASE = Network.TESTNET_NETWORK_PASSPHRASE
EXPLORER_TX_URL = "https://stellar.expert/explorer/testnet/tx/{tx_hash}"
EXPLORER_ACCOUNT_URL = "https://stellar.expert/explorer/testnet/account/{address}"
HORIZON_TX_URL = HORIZON_TESTNET_URL + "/transactions/{tx_hash}"


class TestnetClientError(RuntimeError):
    """Raised when Friendbot or Horizon rejects a request."""


def explorer_tx_url(tx_hash: str) -> str:
    return EXPLORER_TX_URL.format(tx_hash=tx_hash)


def horizon_tx_url(tx_hash: str) -> str:
    return HORIZON_TX_URL.format(tx_hash=tx_hash)


def generate_account() -> Keypair:
    """Fresh random Stellar keypair (secret stays in memory only)."""
    return Keypair.random()


class StellarTestnetClient:
    """Thin, honest wrapper around Stellar Testnet Horizon + Friendbot."""

    def __init__(
        self,
        horizon_url: str = HORIZON_TESTNET_URL,
        friendbot_url: str = FRIENDBOT_URL,
        network_passphrase: str = NETWORK_PASSPHRASE,
        request_timeout: int = 30,
    ) -> None:
        if network_passphrase != Network.TESTNET_NETWORK_PASSPHRASE:
            raise TestnetClientError("DrawProof Stellar client is TESTNET ONLY")
        self.horizon_url = horizon_url
        self.friendbot_url = friendbot_url
        self.network_passphrase = network_passphrase
        self.request_timeout = request_timeout
        self.server = Server(horizon_url)

    # -- accounts ---------------------------------------------------------
    def fund_via_friendbot(self, public_key: str) -> dict[str, Any]:
        """Fund a new testnet account for free with Friendbot."""
        core.validate_address(public_key)
        url = f"{self.friendbot_url}?{urllib.parse.urlencode({'addr': public_key})}"
        req = urllib.request.Request(url, headers={"User-Agent": "drawproof-stellar/1.0"})
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=self.request_timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                return {
                    "public_key": public_key,
                    "friendbot_tx_hash": body.get("hash"),
                    "ledger": body.get("ledger"),
                    "successful": body.get("successful", True),
                }
            except Exception as exc:  # noqa: BLE001 - retry Friendbot hiccups
                last_err = exc
                time.sleep(1.5 * (attempt + 1))
        raise TestnetClientError(f"Friendbot funding failed for {public_key}: {last_err}")

    def create_funded_account(self) -> Keypair:
        kp = Keypair.random()
        self.fund_via_friendbot(kp.public_key)
        return kp

    # -- transaction plumbing ---------------------------------------------
    def _base_fee(self) -> int:
        try:
            fee = int(self.server.fetch_base_fee())
            return max(fee, 100)
        except Exception:  # noqa: BLE001
            return 100

    def _submit(self, builder: TransactionBuilder, signer: Keypair) -> dict[str, Any]:
        tx = builder.build()
        tx.sign(signer)
        resp = self.server.submit_transaction(tx)
        if not isinstance(resp, dict):
            resp = getattr(resp, "__dict__", {}) or {}
        tx_hash = resp.get("hash") or tx.hash_hex()
        return {
            "tx_hash": tx_hash,
            "ledger": resp.get("ledger"),
            "created_at": resp.get("created_at"),
            "successful": resp.get("successful", True),
            "horizon_url": horizon_tx_url(tx_hash),
            "stellar_expert_url": explorer_tx_url(tx_hash),
        }

    def _builder(self, account_public: str, memo: str) -> TransactionBuilder:
        account = self.server.load_account(account_public)
        builder = TransactionBuilder(
            account, self.network_passphrase, base_fee=self._base_fee()
        ).add_text_memo(memo)
        builder.set_timeout(120)
        return builder

    # -- protocol actions -------------------------------------------------
    def commit(
        self,
        organizer: Keypair,
        draw_id: str,
        commitment_hex: str,
        winner_count: int = 1,
    ) -> dict[str, Any]:
        core.validate_hex64(commitment_hex, "commitment_hex")
        key = core.commit_key(draw_id, winner_count)
        core.check_value(commitment_hex)
        builder = self._builder(organizer.public_key, core.memo_for(draw_id, "COMMIT"))
        builder.append_manage_data_op(key, commitment_hex)
        result = self._submit(builder, organizer)
        result.update({
            "event": "COMMIT",
            "draw_id": draw_id,
            "data_key": key,
            "data_value": commitment_hex,
            "winner_count": winner_count,
        })
        return result

    def enter(
        self,
        participant: Keypair,
        organizer_public: str,
        draw_id: str,
        entry_payment_xlm: str = "0.01",
    ) -> dict[str, Any]:
        core.validate_address(organizer_public)
        key = core.enter_key(draw_id)
        value = core.entry_digest(draw_id, participant.public_key)
        core.check_value(value)
        builder = self._builder(participant.public_key, core.memo_for(draw_id, "ENTER"))
        builder.append_manage_data_op(key, value)
        builder.append_payment_op(organizer_public, Asset.native(), entry_payment_xlm)
        result = self._submit(builder, participant)
        result.update({
            "event": "ENTER",
            "draw_id": draw_id,
            "participant": participant.public_key,
            "data_key": key,
            "data_value": value,
            "payment_xlm": entry_payment_xlm,
        })
        return result

    def reveal(self, organizer: Keypair, draw_id: str, seed_hex: str) -> dict[str, Any]:
        core.validate_hex64(seed_hex, "seed_hex")
        key = core.reveal_key(draw_id)
        core.check_value(seed_hex)
        builder = self._builder(organizer.public_key, core.memo_for(draw_id, "REVEAL"))
        builder.append_manage_data_op(key, seed_hex)
        result = self._submit(builder, organizer)
        result.update({
            "event": "REVEAL",
            "draw_id": draw_id,
            "data_key": key,
            "data_value": seed_hex,
        })
        return result

    def settle(self, organizer: Keypair, draw_id: str, digest_hex: str) -> dict[str, Any]:
        core.validate_hex64(digest_hex, "digest_hex")
        key = core.settle_key(draw_id)
        core.check_value(digest_hex)
        builder = self._builder(organizer.public_key, core.memo_for(draw_id, "SETTLE"))
        builder.append_manage_data_op(key, digest_hex)
        result = self._submit(builder, organizer)
        result.update({
            "event": "SETTLE",
            "draw_id": draw_id,
            "data_key": key,
            "data_value": digest_hex,
        })
        return result

    def cancel(
        self, organizer: Keypair, draw_id: str, reason: str = "organizer_cancelled"
    ) -> dict[str, Any]:
        key = core.cancel_key(draw_id)
        value = core.cancel_value(reason)
        builder = self._builder(organizer.public_key, core.memo_for(draw_id, "CANCEL"))
        builder.append_manage_data_op(key, value)
        result = self._submit(builder, organizer)
        result.update({
            "event": "CANCEL",
            "draw_id": draw_id,
            "data_key": key,
            "data_value": value,
            "reason": reason,
        })
        return result

    # -- read helpers -----------------------------------------------------
    def fetch_account_data(self, public_key: str) -> dict[str, str]:
        """Current on-chain manage_data entries of an account (decoded UTF-8)."""
        account = self.server.accounts().account_id(public_key).call()
        data = getattr(account, "data", None) or account.get("data", {})
        out: dict[str, str] = {}
        import base64

        for k, v in data.items():
            try:
                out[k] = base64.b64decode(v).decode("utf-8")
            except Exception:  # noqa: BLE001
                out[k] = v
        return out
