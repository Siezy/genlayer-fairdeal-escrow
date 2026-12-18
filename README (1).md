# FairDeal — AI-Juried Escrow for Trustless P2P Trade (v4)

An Intelligent Contract on GenLayer that escrows a peer-to-peer deal and
replaces the human arbitrator with an AI jury whose ruling validators must
agree on exactly — verdict **and** payout amounts — before any funds move.

Deployed on Studionet (chain 61999):
`0x5227ab2d63d151CA7a16f5b04D7e2C50eFC65b28`
Explorer: https://explorer-studio.genlayer.com/address/0x5227ab2d63d151CA7a16f5b04D7e2C50eFC65b28

## The problem

Two strangers want to trade — a logo, a service, a digital item — but
neither trusts the other to go first. Classic escrow needs a human
arbitrator. FairDeal locks the buyer's GEN in the contract and lets an
AI jury decide disputes, validated on-chain by GenLayer's Equivalence
Principle. Dispute resolution is genuinely subjective: no deterministic
contract can decide whether partial delivery was worth 40% or 60%.

## Flow

1. **Buyer** creates a deal and locks GEN in one payable call
   (`create_deal`), choosing a delivery window and a dispute-response
   window (seconds).
2. **Seller** marks the deal delivered (`mark_delivered`) before the
   delivery deadline.
3. Happy path: buyer confirms (`confirm_delivery`) → full amount to the
   seller. Before delivery, the buyer can cancel (`cancel_deal`) for a
   full refund.
4. **Timeouts:** if the seller never delivers by the deadline, the buyer
   claims a full timeout refund (`claim_timeout_refund`) and late
   delivery reverts. If the seller never answers a dispute within its
   window, the buyer claims a full refund (`claim_dispute_timeout`) and
   a late answer reverts. Funds can never stay locked behind silence.
5. **Dispute:** buyer opens with evidence (`open_dispute`), seller
   answers with theirs (`resolve_dispute`) — both authenticated by the
   sender check. The AI jury rules release (100% seller), refund (100%
   buyer), or split (a percentage each way), and both transfers are
   emitted in that single call, after consensus.

## The v4 fix: exact agreement on verdict and payout

v3 of this contract was submitted to the GenLayer Builders portal and
rejected by the steward with this feedback:

> Resolve a dispute where both parties agree on partial delivery but put
> its value at 40% and 60%, with no itemized price. Both 40% and 60%
> splits can fit the evidence, but the leader's share controls the
> transfer without requiring validators to agree on the payout. Require
> agreement on the normalized verdict and payout amounts before sending
> either transfer.

v3 used `prompt_comparative` with a principle that only required the
verdict direction to fit the evidence, so a leader's 40% and a
validator's 60% could both pass while the leader's share alone
controlled the money. v4 fixes this structurally:

- The jury's raw answer is **normalized inside the non-deterministic
  block** to a canonical verdict string: `release:100`, `refund:0`, or
  `split:<percent>` (integer percent, multiple of 10).
- That string is validated with **`gl.eq_principle.strict_eq`**: every
  validator independently runs the jury and must derive the exact same
  normalized verdict — same direction **and** same seller-share percent
  — or consensus fails and neither transfer is sent.
- Both payout amounts are computed **deterministically** from the agreed
  percent (seller = total × pct / 100, buyer = remainder), so agreement
  on the percent is agreement on the exact amounts each side receives.
- Safe failure: unreadable jury output normalizes to `invalid` and
  reverts; validator disagreement fails consensus. Either way funds
  stay locked and the dispute can be resolved again within its window.
- The jury prompt fixes the percent grid (multiples of 10) and the
  valuation rule for the steward's scenario: when both parties agree
  delivery was partial but dispute its value with no itemized price, the
  share is the midpoint of the two claimed shares, rounded to the
  nearest 10 — making exact agreement reachable without making the
  verdict mechanical.

## Tested on Studionet (1 GEN deals, all finalized)

| Deal | Scenario | Result |
|---|---|---|
| 0 | Happy path: create → deliver → confirm | `release:100`, seller paid 1 GEN |
| 1 | Cancel before delivery | `refund:0`, buyer refunded 1 GEN |
| 2 | Steward scenario: partial delivery valued 40% vs 60%, no itemized price | `split:50`, 0.5 GEN each, under strict_eq exact agreement |
| 3 | Seller silent past delivery deadline | `TIMEOUT_REFUNDED`, buyer refunded 1 GEN |
| 4 | Seller never answers dispute | `refund:0`, buyer refunded 1 GEN |

Contract balance after all five deals: **0**. All 22 transactions
(deploy, calls, outbound transfers) are FINALIZED / SUCCESS on the
explorer link above. Key hashes:

- Deploy: `0x90bc412fe64fcb79721cf30dab29ea01d955cc22476c6522396d54e868d378fe`
- Dispute resolution (split:50): `0xafd9f4a857b2b30de0b14932669542d6d7f08ee759169d0b60f04898ef9e8804`
- Delivery timeout refund: `0x30fcb49f6180213d1d6264c1360ac8cb4f252d420278f8d2435dae902a936960`
- Dispute timeout refund: `0x8ce3b54450207367c4d4916811ecf73fff915b710120bd079aa0ec042d6b4dd1`

## Implementation notes

- Python Intelligent Contract, header v0.4.0, Depends pin
  `py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0`.
- Canonical imports: `import genlayer as gl` +
  `from genlayer.types import *`.
- Deals stored as JSON strings in `gl.storage.TreeMap[u32, str]`.
- Payouts to EOAs via an EVM contract interface + `emit_transfer`.
- Deadlines use the deterministic transaction timestamp (GenVM pins
  `datetime.now(timezone.utc)`), so every validator computes the same
  comparison.

Testnet only — amounts are test GEN on Studionet.
