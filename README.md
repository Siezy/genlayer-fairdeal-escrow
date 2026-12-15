# FairDeal — AI-Juried Escrow for Trustless P2P Trade

An Intelligent Contract on GenLayer that solves the oldest problem in
peer-to-peer trade: who goes first when buyer and seller don't trust
each other?

- A buyer locks GEN in escrow with one payable call (`create_deal`).
- The seller marks the deal delivered (`mark_delivered`).
- If the buyer confirms (`confirm_delivery`), the full amount is
  released to the seller.
- If the seller never delivers, the buyer can cancel while the deal is
  still funded (`cancel_deal`) for a full refund.
- When the two sides disagree, there is no human arbitrator. The buyer
  opens a dispute with their evidence (`open_dispute`), the seller
  answers with theirs (`respond_dispute`, authenticated by the sender
  check), and an AI jury reads both sides and rules (`resolve_dispute`):
  **release** (100% seller), **refund** (100% buyer), or **split** (a
  percentage for the share actually delivered). The ruling is validated
  on-chain through the Equivalence Principle (`prompt_comparative`, the
  same pattern as the official Wizard of Coin contract) before any
  funds move. If the jury returns unreadable output, the transaction
  reverts and the funds stay locked, so a bad ruling can never drain
  the escrow.

State machine: `FUNDED → DELIVERED → COMPLETED / CANCELLED / DISPUTED → RESOLVED`.

## Deployed instance (Studionet, chain 61999)

- **Contract:** `0xAf708fe3B24A13A5d0A3c36351B7bbB0ae7170aA`
- **Deploy tx:** `0xfa8ee5df12ca077dbc4aaf6288d0b05adede0eee5cda1a273efacd973c8fbed3`
- **Explorer:** https://explorer-studio.genlayer.com/address/0xAf708fe3B24A13A5d0A3c36351B7bbB0ae7170aA

All 14 transactions on the contract are FINALIZED, every GenVM call
succeeded with Consensus Accepted, and the final contract balance is
0 GEN.

## Tested scenarios (all passed, 9 Dec 2026)

| Deal | Path | Result |
|------|------|--------|
| 0 | create → deliver → confirm | COMPLETED, seller paid 1 GEN |
| 1 | create → deliver → dispute → AI jury | RESOLVED, jury ruled **SPLIT 50/50** — both sides' evidence was contradictory and thin, so the jury applied its 50/50 rule; 0.5 GEN to each side |
| 2 | create → cancel before delivery | CANCELLED, full refund to buyer |

Dispute-resolution tx:
`0x79d2dc7ac16084e95bbec9381774d6407d9b0123b5c2228c7d4c9d9ced5a894a`

## Why this matters for GenLayer

Dispute resolution is a genuinely subjective decision that no
deterministic contract can make. FairDeal applies GenLayer's core
thesis — trustless decision-making — to commerce instead of a game:
real GEN moves, the jury's reasoning is recorded on-chain, and anyone
can replay the three scenarios against the deployed address.

## Honest limitations (v1)

- No delivery deadline yet: if the seller goes silent after a dispute
  is opened, funds stay locked until they respond. A timeout with
  automatic refund is planned for v2.
- Evidence is free text only; the jury cannot fetch external links.
- Jury outcomes are non-deterministic between runs (consensus can fail
  and the resolve call must be retried; funds stay locked meanwhile).

## Run it yourself

Deploy `fair_deal_escrow_v3.py` in GenLayer Studio on Studionet
(chain 61999), then replay the three scenarios above. Each test deal
locks 1 GEN and returns it on completion; total fees are under
0.005 GEN.
