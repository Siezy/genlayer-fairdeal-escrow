# v0.4.0
# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }
"""
FairDeal v4 — AI-juried escrow for trustless peer-to-peer trade on GenLayer.

Problem: two strangers want to trade (a logo, a service, a digital item)
but neither trusts the other to go first. Classic escrow needs a human
arbitrator; this contract replaces the arbitrator with an AI jury whose
ruling is validated on-chain by GenLayer's Equivalence Principle.

Flow:
  1. BUYER creates a deal and locks GEN in one payable call, choosing a
     delivery window and a dispute-response window (seconds).
  2. SELLER marks the deal delivered before the delivery deadline.
  3. Happy path: BUYER confirms -> full amount released to the seller.
     If the seller never delivers, BUYER cancels while FUNDED -> full
     refund; after the delivery deadline the buyer can also claim a
     timeout refund, so funds can never stay locked behind a silent
     seller.
  4. Dispute path: BUYER opens a dispute with their evidence (plain
     words). SELLER answers with their evidence (their call, so their
     words are authenticated by the sender check) before the dispute
     deadline; if the seller never answers, the buyer claims a full
     refund once the window closes. Otherwise an AI jury reads both
     sides and rules: release (100% seller), refund (100% buyer), or
     split (a percentage each way). Funds move in the same transaction,
     only after consensus on the exact payout (see below).

CHANGES vs v3 (v3 was submitted to the GenLayer Builders portal and
rejected by the steward; this version is built directly on that
feedback):

  1. EXACT AGREEMENT ON THE NORMALIZED VERDICT AND PAYOUT AMOUNTS.
     Steward scenario: both parties agree delivery was partial but put
     its value at 40% and 60%, with no itemized price. In v3 the jury
     ran under prompt_comparative with a principle that only required
     the verdict direction to fit the evidence, so a leader's 40% and
     a validator's 60% could both "fit" while the leader's share alone
     controlled the transfer. v4 fixes this structurally:
       - The jury's raw answer is normalized INSIDE the
         non-deterministic block to a canonical verdict string,
         "release:100", "refund:0", or "split:<percent>" with the
         percent an integer multiple of 10.
       - That canonical string is validated with
         gl.eq_principle.strict_eq: every validator independently runs
         the jury and must derive the EXACT same normalized verdict —
         same direction AND same seller-share percent — or consensus
         fails and no transfer is sent.
       - Both payout amounts are then computed deterministically from
         the agreed percent (seller = total * pct // 100, buyer = the
         remainder), so agreement on the percent IS agreement on the
         exact amounts each side receives. Neither transfer is emitted
         before that agreement exists; both are emitted in the single
         resolve call after it.
       - Safe failure kept: unreadable jury output normalizes to
         "invalid" and reverts deterministically; disagreement fails
         consensus. Either way funds stay locked and the dispute can
         be resolved again within its window.
     To make exact agreement reachable without making the verdict
     mechanical, the jury prompt fixes the percent grid (multiples of
     10) and the valuation rule for the steward's scenario: when both
     parties agree delivery was partial but dispute its value with no
     itemized price, the share is the midpoint of the two claimed
     shares, rounded to the nearest 10.

  2. DELIVERY DEADLINE / TIMEOUTS (promised as the v2 improvement in
     the original submission, now implemented):
       - Delivery deadline: if the seller has not marked delivery by
         the deadline, mark_delivered reverts and the buyer can claim
         a full timeout refund.
       - Dispute-response deadline: if the seller never answers a
         dispute within its window, the buyer claims a full refund;
         a late answer reverts.
     Time is the deterministic transaction timestamp: GenVM pins
     datetime.now(timezone.utc) to the transaction datetime, so every
     validator computes the same deadline comparison.

  Unchanged from v3: payable create, sender-authenticated evidence,
  cancel-while-funded full refund, confirm releases the full amount,
  JSON-string deals in gl.storage.TreeMap[u32, str], canonical import
  block (`import genlayer as gl` + `from genlayer.types import *`),
  _Recipient + emit_transfer payouts to EOAs.

Testnet only. Amounts here are test GEN on Studionet (chain 61999).
"""

import genlayer as gl
from genlayer.types import *
import json
from datetime import datetime, timezone

# Window bounds (seconds). Short minimums keep the contract testable;
# caps keep a deal from being locked for an unreasonable time.
MIN_WINDOW_SECONDS = 30
MAX_DELIVERY_WINDOW_SECONDS = 90 * 24 * 3600
MAX_DISPUTE_WINDOW_SECONDS = 30 * 24 * 3600


def _now() -> int:
    """Deterministic per-transaction Unix timestamp (seconds).

    GenVM pins the stdlib clock to the transaction datetime, so every
    validator sees the same value and deadline comparisons are
    consensus-safe.
    """
    return int(datetime.now(timezone.utc).timestamp())


@gl.evm.contract_interface
class _Recipient:
    """Minimal EVM interface used to pay an EOA (external message)."""

    class View:
        pass

    class Write:
        pass


class FairDealEscrow(gl.contract.Contract):
    deal_count: u32
    # deal_id -> JSON-encoded deal dict (see create_deal for the fields).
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
    ) -> str:
        """Run the AI jury and return the CANONICAL verdict string.

        Returns "release:100", "refund:0", or "split:<percent>".
        Validators must agree on this exact string (strict_eq), so
        consensus pins both the verdict and the seller-share percent —
        and therefore both payout amounts, which are derived from the
        percent deterministically. Unreadable jury output normalizes
        to "invalid", which the caller turns into a revert.
        """
        prompt = f"""You are an impartial escrow arbitrator. A buyer locked GEN in an on-chain escrow for the deal below. The seller claims delivery, the buyer disputes it. Decide who gets the money based ONLY on the evidence below — not on sympathy, and not on who wrote more.

DEAL: {description}

BUYER'S CLAIM: {buyer_evidence}

SELLER'S DEFENCE: {seller_evidence}

Rules:
- "release" (seller gets 100%) only if the evidence shows the seller delivered what was agreed.
- "refund" (buyer gets 100%) only if the evidence shows the seller did not deliver, delivered something materially different, or acted in bad faith.
- "split" only if delivery was partial — the seller delivered part of what was agreed. Set "seller_share_percent" to the share of the value the seller actually delivered.
- "seller_share_percent" must be a multiple of 10 (10, 20, ..., 90 for a split).
- If both parties agree delivery was partial but disagree on its value, and neither side gives an itemized price for the delivered part, set the share to the midpoint of the two claimed shares, rounded to the nearest multiple of 10.
- If the evidence is too thin to prove either side, prefer "split" 50/50 over a total win for one side.

Respond using ONLY the following JSON format, nothing else:
{{
  "verdict": "release" | "refund" | "split",
  "seller_share_percent": int
}}

It is mandatory that you respond only using the JSON format above, nothing else. Don't include any other words or characters, your output must be only JSON without any formatting prefix or suffix. This result should be perfectly parseable by a JSON parser without errors.
"""

        def get_normalized_verdict() -> str:
            result = gl.nondet.exec_prompt(prompt)
            result = result.replace("```json", "").replace("```", "")
            print(result)
            # Normalize the raw jury answer to the canonical verdict.
            # This normalization is what validators compare exactly:
            # same verdict AND same percent, or no consensus.
            try:
                ruling = json.loads(result)
            except Exception:
                return "invalid"
            if not isinstance(ruling, dict):
                return "invalid"
            verdict = ruling.get("verdict", "")
            pct = ruling.get("seller_share_percent", 0)
            if not isinstance(pct, int) or isinstance(pct, bool):
                return "invalid"
            if verdict == "release":
                return "release:100"
            if verdict == "refund":
                return "refund:0"
            if verdict != "split":
                return "invalid"
            # Round to the percent grid the prompt mandates, then fold
            # the extremes into the total-win verdicts.
            pct = max(0, min(100, ((pct + 5) // 10) * 10))
            if pct == 0:
                return "refund:0"
            if pct == 100:
                return "release:100"
            return f"split:{pct}"

        # Exact agreement: every validator independently derives the
        # normalized verdict and must match the leader's string byte
        # for byte. A 40% leader and a 60% validator do NOT agree, so
        # consensus fails and neither transfer is sent.
        return gl.eq_principle.strict_eq(get_normalized_verdict)

    # ------------------------------------------------------------------
    # Buyer: create + fund a deal (one payable call)
    # ------------------------------------------------------------------

    @gl.public.write.payable
    def create_deal(
        self,
        seller: str,
        description: str,
        delivery_window_seconds: u32,
        dispute_response_window_seconds: u32,
    ) -> u32:
        amount = gl.message.value
        if amount == 0:
            raise gl.vm.UserError("fund the deal with some GEN")
        if not description.strip():
            raise gl.vm.UserError("describe what is being bought")
        delivery_window = int(delivery_window_seconds)
        dispute_window = int(dispute_response_window_seconds)
        if not MIN_WINDOW_SECONDS <= delivery_window <= MAX_DELIVERY_WINDOW_SECONDS:
            raise gl.vm.UserError("delivery window out of range")
        if not MIN_WINDOW_SECONDS <= dispute_window <= MAX_DISPUTE_WINDOW_SECONDS:
            raise gl.vm.UserError("dispute response window out of range")
        try:
            seller_address = Address(seller)
        except Exception:
            raise gl.vm.UserError("invalid seller address")
        buyer = str(gl.message.sender_address)
        if buyer.lower() == seller_address.as_hex.lower():
            raise gl.vm.UserError("buyer and seller must be different")

        now = _now()
        deal_id = self.deal_count
        deal = {
            "deal_id": int(deal_id),
            "buyer": buyer,
            "seller": seller_address.as_hex,
            "description": description,
            "amount_wei": int(amount),
            "status": "FUNDED",
            "created_at": now,
            "delivery_deadline": now + delivery_window,
            "dispute_response_window_seconds": dispute_window,
            "dispute_deadline": 0,
            "buyer_evidence": "",
            "seller_evidence": "",
            "ruling": "",
            "seller_amount_wei": 0,
            "buyer_amount_wei": 0,
        }
        self._save_deal(deal_id, deal)
        self.deal_count = int(deal_id) + 1
        return deal_id

    # ------------------------------------------------------------------
    # Seller: mark the deal delivered (before the delivery deadline)
    # ------------------------------------------------------------------

    @gl.public.write
    def mark_delivered(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["seller"].lower():
            raise gl.vm.UserError("only the seller can mark delivery")
        if deal["status"] != "FUNDED":
            raise gl.vm.UserError("deal is not awaiting delivery")
        if _now() > int(deal["delivery_deadline"]):
            raise gl.vm.UserError("delivery deadline has passed")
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
        total = int(deal["amount_wei"])
        self._pay(deal["seller"], total)
        deal["status"] = "COMPLETED"
        deal["ruling"] = "release:100"
        deal["seller_amount_wei"] = total
        deal["buyer_amount_wei"] = 0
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
        total = int(deal["amount_wei"])
        self._pay(deal["buyer"], total)
        deal["status"] = "CANCELLED"
        deal["ruling"] = "refund:0"
        deal["seller_amount_wei"] = 0
        deal["buyer_amount_wei"] = total
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Buyer: seller silent past the delivery deadline -> full refund
    # ------------------------------------------------------------------

    @gl.public.write
    def claim_timeout_refund(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["buyer"].lower():
            raise gl.vm.UserError("only the buyer can claim a timeout refund")
        if deal["status"] != "FUNDED":
            raise gl.vm.UserError("deal is not awaiting delivery")
        if _now() <= int(deal["delivery_deadline"]):
            raise gl.vm.UserError("delivery deadline has not passed yet")
        total = int(deal["amount_wei"])
        self._pay(deal["buyer"], total)
        deal["status"] = "TIMEOUT_REFUNDED"
        deal["ruling"] = "refund:0"
        deal["seller_amount_wei"] = 0
        deal["buyer_amount_wei"] = total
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
        deal["dispute_deadline"] = _now() + int(
            deal["dispute_response_window_seconds"]
        )
        deal["status"] = "DISPUTED"
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Seller: answer the dispute -> AI jury rules under exact
    # agreement on the normalized verdict, then both transfers move
    # ------------------------------------------------------------------

    @gl.public.write
    def resolve_dispute(self, deal_id: u32, seller_evidence: str) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["seller"].lower():
            raise gl.vm.UserError("only the seller can answer a dispute")
        if deal["status"] != "DISPUTED":
            raise gl.vm.UserError("deal is not in dispute")
        if _now() > int(deal["dispute_deadline"]):
            raise gl.vm.UserError("dispute response deadline has passed")
        if not seller_evidence.strip():
            raise gl.vm.UserError("seller must present their side")

        # Consensus first: strict_eq on the canonical verdict means
        # validators agreed on the verdict AND the exact seller-share
        # percent. Only then are amounts computed and transfers sent.
        canonical = self._jury_rule(
            deal["description"], deal["buyer_evidence"], seller_evidence
        )
        if canonical == "invalid":
            raise gl.vm.UserError(
                "jury returned an unreadable verdict, try resolving again"
            )
        verdict, _, pct_text = canonical.partition(":")
        seller_pct = int(pct_text)

        total = int(deal["amount_wei"])
        seller_amount = total * seller_pct // 100
        buyer_amount = total - seller_amount
        self._pay(deal["seller"], seller_amount)
        self._pay(deal["buyer"], buyer_amount)

        deal["seller_evidence"] = seller_evidence
        deal["status"] = "RESOLVED"
        deal["ruling"] = canonical
        deal["seller_amount_wei"] = seller_amount
        deal["buyer_amount_wei"] = buyer_amount
        self._save_deal(deal_id, deal)

    # ------------------------------------------------------------------
    # Buyer: seller never answered the dispute -> full refund
    # ------------------------------------------------------------------

    @gl.public.write
    def claim_dispute_timeout(self, deal_id: u32) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["buyer"].lower():
            raise gl.vm.UserError("only the buyer can claim a dispute timeout")
        if deal["status"] != "DISPUTED":
            raise gl.vm.UserError("deal is not in dispute")
        if _now() <= int(deal["dispute_deadline"]):
            raise gl.vm.UserError("dispute response deadline has not passed yet")
        total = int(deal["amount_wei"])
        self._pay(deal["buyer"], total)
        deal["status"] = "RESOLVED"
        deal["ruling"] = "refund:0"
        deal["seller_amount_wei"] = 0
        deal["buyer_amount_wei"] = total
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
