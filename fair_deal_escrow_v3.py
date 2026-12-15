# v0.4.0
# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }
"""
FairDeal v3 — AI-juried escrow for trustless peer-to-peer trade on GenLayer.

Problem: two strangers want to trade (a logo, a service, a digital item)
but neither trusts the other to go first. Classic escrow needs a human
arbitrator; this contract replaces the arbitrator with an AI jury whose
ruling is validated on-chain by GenLayer's Equivalence Principle.

Flow:
  1. BUYER creates a deal and locks GEN in one payable call.
  2. SELLER marks the deal delivered.
  3. Happy path: BUYER confirms -> full amount released to the seller.
     If the seller never delivers, BUYER cancels while FUNDED -> full refund.
  4. Dispute path: BUYER opens a dispute with their evidence (plain words).
     SELLER answers the dispute with their evidence (their call, so their
     words are authenticated by the sender check). An AI jury reads both
     sides and rules: release (100% seller), refund (100% buyer), or split
     (a percentage each way). Funds move in the same transaction.

Why this is a genuine GenLayer use case (not a game):
  - The dispute verdict is subjective — no deterministic contract can
    decide it. The LLM decides, and validators must agree under the
    Equivalence Principle before the ruling becomes final.
  - Real value moves: GEN is locked, released, refunded, or split
    through payable methods and external messages to EOAs.
  - Safe failure: if the jury returns garbage, the transaction reverts
    and the funds stay locked — the dispute can simply be resolved again.

CHANGES vs v1 (v1 failed Run & Debug in Studio v0.123.7 with
"Could not load contract schema." / VM_ERROR "invalid_contract runner
malformed"). Root cause, proven by reproducing the failure locally with
the real py-genlayer runner (genlayer-test Direct Mode) — v1 died at
module load with `NameError: name 'gl' is not defined` at
`@gl.evm.contract_interface`:
  1. `from genlayer import *` does NOT bind the name `gl`. The SDK's
     `genlayer/__init__.py` `__all__` lists types (Address, u32, u256,
     ...) and submodules (contract, storage, evm, ...) but NOT `gl`.
     `gl` only exists when you write `import genlayer as gl`.
     Fixed: canonical import block used by every current official
     example (wizard_of_coin, faucet, tip_jar, _hello_world):
         import genlayer as gl
         from genlayer.types import *
         import json
  2. Base class is now `gl.contract.Contract` (all current examples),
     not `gl.Contract`.
  3. `TreeMap` is `gl.storage.TreeMap` (user_storage / llm_erc20
     pattern). Bare `TreeMap` is not exported by `genlayer.types`.
  4. Storage: deals are now JSON strings in
     `gl.storage.TreeMap[u32, str]` (the tutorial's own pattern:
     `self.games[u256(game_id)] = json.dumps(state)`), NOT a
     `@allow_storage @dataclass` in `TreeMap[u32, Deal]`. Reasons:
     (a) `@allow_storage` does not exist in the current SDK at all —
         the current decorator is `@allow` (genlayer.storage._internal)
         and bare `allow_storage` would be a second NameError;
     (b) a deployed contract's own field note (Preflight, Studio
         Explorer) reports that assigning a freshly built
         @allow_storage dataclass into a TreeMap slot can fail with a
         storage serialization error in Studio, and recommends
         primitive maps. The external behaviour is unchanged:
         get_deal returns the same JSON shape as v1.
  5. Header version bumped `# v0.1.0` -> `# v0.3.0` to match every
     current official example (wizard, tip_jar, faucet, _hello_world).
     The Depends pin is UNCHANGED (same pin as the current official
     wizard_of_coin.py).
  6. `u32(...)` / `u256(...)` constructor calls removed where a plain
     int does the same job (tip_jar assigns plain ints to u256 fields);
     amounts are plain ints inside the JSON deal dict.
  Unchanged on purpose (each verified against a current official
  example): `_Recipient` + `emit_transfer` (faucet.py, verbatim),
  `@gl.public.write.payable` + `gl.message.value` (tip_jar/faucet),
  `gl.message.sender_address`, `Address(...)` / `.as_hex`
  (llm_erc20/user_storage), `self.balance` (tip_jar),
  `gl.eq_principle.prompt_comparative` + `print()` inside the closure
  (wizard_of_coin), `-> int` return on get_deal_count (llm_erc20).

Testnet only. Amounts here are test GEN on Studionet (chain 61999).

STILL NOT PROVABLE WITHOUT STUDIO (see report): whether Studio's
hosted Run & Debug accepts this exact file end-to-end (schema load was
reproduced locally with the newest runner bundle; Studio v0.123.7
ships an older runner build), and whether the "You need at least one
validator" panel warning blocks Deploy (it is a separate environment
warning, not the schema failure — hello_world loads its schema in the
same panel).
"""

import genlayer as gl
from genlayer.types import *
import json


@gl.evm.contract_interface
class _Recipient:
    """Minimal EVM interface used to pay an EOA (external message)."""

    class View:
        pass

    class Write:
        pass


class FairDealEscrow(gl.contract.Contract):
    deal_count: u32
    # deal_id -> JSON-encoded deal dict (see _new_deal for the fields).
    # JSON strings instead of a @allow_storage dataclass: the tutorial's
    # own storage pattern, and it avoids the dataclass-in-TreeMap
    # serialization failures reported against current Studio.
    deals: gl.storage.TreeMap[u32, str]

    def __init__(self):
        self.deal_count = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_deal(self, deal_id: u32) -> dict:
        if deal_id not in self.deals:
            raise gl.vm.UserError("deal does not exist")
        return json.loads(self.deals[deal_id])

    def _save_deal(self, deal_id: u32, deal: dict) -> None:
        self.deals[deal_id] = json.dumps(deal)

    def _pay(self, recipient: str, amount: int) -> None:
        # Zero-amount transfers are skipped: nothing to send.
        if amount == 0:
            return
        _Recipient(Address(recipient)).emit_transfer(value=amount)

    def _jury_rule(
        self, description: str, buyer_evidence: str, seller_evidence: str
    ) -> dict:
        prompt = f"""You are an impartial escrow arbitrator. A buyer locked GEN in an on-chain escrow for the deal below. The seller claims delivery, the buyer disputes it. Decide who gets the money based ONLY on the evidence below — not on sympathy, and not on who wrote more.

DEAL: {description}

BUYER'S CLAIM: {buyer_evidence}

SELLER'S DEFENCE: {seller_evidence}

Rules:
- "release" (seller gets 100%) only if the evidence shows the seller delivered what was agreed.
- "refund" (buyer gets 100%) only if the evidence shows the seller did not deliver, delivered something materially different, or acted in bad faith.
- "split" only if delivery was partial — the seller delivered part of what was agreed. Set "seller_share_percent" to the share of the value the seller actually delivered (0-100).
- If the evidence is too thin to prove either side, prefer "split" 50/50 over a total win for one side, and say so in the reasoning.

Respond using ONLY the following JSON format, nothing else:
{{
  "reasoning": str,
  "verdict": "release" | "refund" | "split",
  "seller_share_percent": int
}}

It is mandatory that you respond only using the JSON format above, nothing else. Don't include any other words or characters, your output must be only JSON without any formatting prefix or suffix. This result should be perfectly parseable by a JSON parser without errors.
"""

        def get_jury_answer():
            result = gl.nondet.exec_prompt(prompt)
            result = result.replace("```json", "").replace("```", "")
            print(result)
            return result

        result = gl.eq_principle.prompt_comparative(
            get_jury_answer,
            "The verdict (release, refund, or split) and the seller share must match the evidence: release only when delivery is proven, refund only when non-delivery or fraud is proven, split only when partial delivery is proven.",
        )

        try:
            ruling = json.loads(result)
        except Exception:
            raise gl.vm.UserError(
                "jury returned an unreadable verdict, try resolving again"
            )
        if not isinstance(ruling, dict):
            raise gl.vm.UserError(
                "jury returned an unreadable verdict, try resolving again"
            )
        verdict = ruling.get("verdict", "")
        if verdict not in ("release", "refund", "split"):
            raise gl.vm.UserError(
                "jury returned an invalid verdict, try resolving again"
            )
        pct = ruling.get("seller_share_percent", 0)
        if not isinstance(pct, int) or pct < 0 or pct > 100:
            raise gl.vm.UserError(
                "jury returned an invalid split percent, try resolving again"
            )
        return ruling

    # ------------------------------------------------------------------
    # Buyer: create + fund a deal (one payable call)
    # ------------------------------------------------------------------

    @gl.public.write.payable
    def create_deal(self, seller: str, description: str) -> u32:
        amount = gl.message.value
        if amount == 0:
            raise gl.vm.UserError("fund the deal with some GEN")
        if not description.strip():
            raise gl.vm.UserError("describe what is being bought")
        try:
            seller_address = Address(seller)
        except Exception:
            raise gl.vm.UserError("invalid seller address")
        buyer = str(gl.message.sender_address)
        if buyer.lower() == seller_address.as_hex.lower():
            raise gl.vm.UserError("buyer and seller must be different")

        deal_id = self.deal_count
        deal = {
            "deal_id": int(deal_id),
            "buyer": buyer,
            "seller": seller_address.as_hex,
            "description": description,
            "amount_wei": int(amount),
            "status": "FUNDED",
            "buyer_evidence": "",
            "seller_evidence": "",
            "ruling": "",
        }
        self._save_deal(deal_id, deal)
        self.deal_count = int(deal_id) + 1
        return deal_id

    # ------------------------------------------------------------------
    # Seller: mark the deal delivered
    # ------------------------------------------------------------------

    @gl.public.write
    def mark_delivered(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["seller"].lower():
            raise gl.vm.UserError("only the seller can mark delivery")
        if deal["status"] != "FUNDED":
            raise gl.vm.UserError("deal is not awaiting delivery")
        deal["status"] = "DELIVERED"
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Buyer: confirm delivery (happy path) -> seller gets paid
    # ------------------------------------------------------------------

    @gl.public.write
    def confirm_delivery(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["buyer"].lower():
            raise gl.vm.UserError("only the buyer can confirm delivery")
        if deal["status"] != "DELIVERED":
            raise gl.vm.UserError("deal is not awaiting confirmation")
        self._pay(deal["seller"], int(deal["amount_wei"]))
        deal["status"] = "COMPLETED"
        deal["ruling"] = "buyer confirmed delivery, full amount released to seller"
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Buyer: cancel before delivery -> full refund
    # ------------------------------------------------------------------

    @gl.public.write
    def cancel_deal(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["buyer"].lower():
            raise gl.vm.UserError("only the buyer can cancel")
        if deal["status"] != "FUNDED":
            raise gl.vm.UserError("only a funded deal can be cancelled")
        self._pay(deal["buyer"], int(deal["amount_wei"]))
        deal["status"] = "CANCELLED"
        deal["ruling"] = "cancelled by buyer before delivery, full amount refunded"
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Buyer: open a dispute with evidence
    # ------------------------------------------------------------------

    @gl.public.write
    def open_dispute(self, deal_id: u32, buyer_evidence: str) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["buyer"].lower():
            raise gl.vm.UserError("only the buyer can open a dispute")
        if deal["status"] != "DELIVERED":
            raise gl.vm.UserError("only a delivered deal can be disputed")
        if not buyer_evidence.strip():
            raise gl.vm.UserError("explain what went wrong")
        deal["buyer_evidence"] = buyer_evidence
        deal["status"] = "DISPUTED"
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Seller: answer the dispute -> AI jury rules, funds move
    # ------------------------------------------------------------------

    @gl.public.write
    def resolve_dispute(self, deal_id: u32, seller_evidence: str) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["seller"].lower():
            raise gl.vm.UserError("only the seller can answer a dispute")
        if deal["status"] != "DISPUTED":
            raise gl.vm.UserError("deal is not in dispute")
        if not seller_evidence.strip():
            raise gl.vm.UserError("seller must present their side")

        ruling = self._jury_rule(
            deal["description"], deal["buyer_evidence"], seller_evidence
        )
        verdict = ruling["verdict"]
        if verdict == "release":
            seller_pct = 100
        elif verdict == "refund":
            seller_pct = 0
        else:
            seller_pct = int(ruling["seller_share_percent"])

        total = int(deal["amount_wei"])
        seller_amount = total * seller_pct // 100
        buyer_amount = total - seller_amount
        self._pay(deal["seller"], seller_amount)
        self._pay(deal["buyer"], buyer_amount)

        deal["seller_evidence"] = seller_evidence
        deal["status"] = "RESOLVED"
        deal["ruling"] = json.dumps(ruling)
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    @gl.public.view
    def get_deal(self, deal_id: u32) -> str:
        if deal_id not in self.deals:
            return ""
        return self.deals[deal_id]

    @gl.public.view
    def get_deal_count(self) -> int:
        return int(self.deal_count)

    @gl.public.view
    def get_balance(self) -> u256:
        return self.balance
