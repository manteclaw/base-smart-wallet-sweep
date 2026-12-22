# base-smart-wallet-sweep

Plan and verify ETH sweeps on Base (OP Stack) — sized from a real gas
estimate against the actual destination, with L1-fee headroom, and
confirmed by receipt + read-back instead of a returned hash.

## The three traps (all learned live, Dec 2026)

1. **Smart-wallet gas.** A plain ETH transfer to an EOA costs 21,000
   gas. To a contract / smart wallet it costs more — ~26,248 measured
   for one real destination. Hardcode 21,000 and the transaction
   **reverts on-chain**. Size from `eth_estimateGas` against the actual
   destination, every time.
2. **The OP-Stack L1 fee.** Base charges an L1 data fee *on top of*
   value + L2 gas. Size a sweep as `value = balance − gas × price`
   exactly and the sequencer rejects it: *"insufficient funds for
   gas \* price + value"*. Leave explicit headroom — this tool defaults
   to 0.00001 ETH beyond the L2 gas cost.
3. **Lying RPC endpoints.** Some public endpoints return a transaction
   hash for `eth_sendRawTransaction` without ever propagating the
   transaction (base.meowrpc.com did this — it even "accepted" a
   garbage payload). **A returned hash is not acceptance.** Broadcast
   via endpoints that answer honestly (the defaults here:
   mainnet.base.org, base-rpc.publicnode.com, base.drpc.org), and call
   a sweep done only when the receipt lands with status 1 *and* the
   post-send nonce/balance read-back matches.

## Usage

Plan mode is the default and signs nothing:

```bash
python3 sweep.py --from 0xSourceAddress --to 0xDestinationAddress
python3 sweep.py --self-test            # offline sizing-math check
python3 -m unittest test_sweep          # full offline test suite
```

The plan prints the balance, the destination-specific gas estimate, the
safety-multiplied gas limit (×1.30), the L1 headroom, the exact sendable
amount, and a `PASS`/`BLOCK` verdict. A balance that doesn't cover L2
gas + headroom BLOCKs — it never produces a doomed transaction.

Execute mode is strictly opt-in and takes the signing key from the
environment only:

```bash
SWEEP_SOURCE_KEY=0x... python3 sweep.py --to 0xDestinationAddress --execute
```

Execute verifies the signature recovers to the source address *before*
broadcasting, then polls for the receipt, asserts status 1, and re-reads
the source nonce and destination balance before printing `CONFIRMED`.
If the read-back doesn't match, it says so instead of claiming success.

## Limits

- ETH only. Token sweeps (ERC-20) have different gas shapes; the same
  three traps apply but this tool doesn't size them.
- Estimates are point-in-time. Gas prices and the L1 fee move; re-run
  the plan if you don't execute promptly — the plan is not a quote.
- Execute mode needs `eth-account` + `eth-utils`
  (`pip install eth-account eth-utils`); plan mode and the tests are
  stdlib-only.
- No real addresses or keys ship with this repo: source and destination
  are arguments, the key is env-only, and the fixtures in the tests are
  arithmetic, not accounts.

## License

MIT — see `LICENSE`.

---
<!-- manteclaw-funnel -->
**More from Manteclaw:** free MCP server with 100 tools (no API key) — add `https://manteclaw-mcp-lite.fly.dev/mcp` to your MCP client. Paid per-call x402 APIs (signed receipts, five chains): https://manteclaw-x402.fly.dev/ · Offline dev-tool bundles: [Signatures, Hashes & Encoding Toolkit](https://payhip.com/b/jqvT4) and more at https://payhip.com/Manteclaw
