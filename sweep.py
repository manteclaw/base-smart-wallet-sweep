#!/usr/bin/env python3
"""base-smart-wallet-sweep — plan and verify ETH sweeps on Base (OP Stack).

Sweeping a worker wallet's ETH to a main wallet looks trivial and fails
in three specific ways, all learned the hard way on Base:

1. SMART-WALLET GAS. A plain transfer to an EOA costs 21,000 gas, but a
   transfer to a contract / smart wallet costs more (~26,248 measured).
   Hardcoding 21,000 produces a transaction that reverts on-chain.
   -> Always size the sweep from eth_estimateGas against the actual
      destination, never from a constant.

2. THE OP-STACK L1 FEE. Base is an OP-Stack chain: the sequencer charges
   an L1 data fee ON TOP of value + L2 gas. Sizing
   value = balance - gas_limit * gas_price exactly gets rejected with
   "insufficient funds for gas * price + value".
   -> Leave explicit headroom (default 0.00001 ETH) beyond the L2 gas.

3. LYING RPC ENDPOINTS. Some public RPC endpoints return a transaction
   hash for eth_sendRawTransaction without ever propagating the
   transaction (base.meowrpc.com did exactly this — it even "accepted"
   a garbage payload). A returned hash is NOT acceptance.
   -> Broadcast only via endpoints you trust, and report success only
      after the receipt lands with status 1 AND the post-send nonce /
      balance read-back matches. This tool's default endpoint list
      excludes meowrpc for that reason.

Modes:
  PLAN (default): read-only. Reads the source balance, estimates gas
  against the real destination, applies the L1 headroom, and prints the
  exact sendable amount with a PASS/BLOCK verdict. Signs nothing.

  EXECUTE (--execute, strictly opt-in): signs locally with the key from
  the SWEEP_SOURCE_KEY environment variable (never a file, never an
  argument), verifies the signature recovers to the source address
  before broadcasting, broadcasts via the trusted endpoints, then polls
  for the receipt and re-reads nonce/balances before saying CONFIRMED.

Usage:
  python3 sweep.py --from 0xSource --to 0xDestination            # plan
  SWEEP_SOURCE_KEY=0x... python3 sweep.py --to 0xDest --execute  # execute
  python3 sweep.py --self-test
"""
import argparse
import json
import os
import subprocess
import sys
import time

CHAIN_ID = 8453  # Base mainnet
# Endpoints that answer honestly. base.meowrpc.com is deliberately NOT
# here: it returns hashes for transactions it never propagates.
DEFAULT_RPCS = ["https://mainnet.base.org",
                "https://base-rpc.publicnode.com",
                "https://base.drpc.org"]
DEFAULT_BUFFER_WEI = 10_000_000_000_000  # 0.00001 ETH of L1-fee headroom
DEFAULT_SAFETY_BPS = 13_000              # gas limit = estimate x 1.30


# ------------------------------------------------------------ plan math
# Pure functions — no I/O. This is the part the self-test pins.

def plan_sweep(balance_wei, gas_estimate, gas_price_wei,
               buffer_wei=DEFAULT_BUFFER_WEI, safety_bps=DEFAULT_SAFETY_BPS):
    """Size a full-balance sweep. Returns the plan dict.

    gas_limit carries a safety multiplier over the estimate (smart
    wallets vary); value is what remains after L2 gas AND the L1-fee
    headroom buffer. value <= 0 is a BLOCK, never a send.
    """
    gas_limit = gas_estimate * safety_bps // 10_000
    gas_cost = gas_limit * gas_price_wei
    value = balance_wei - gas_cost - buffer_wei
    return {
        "balance_wei": balance_wei,
        "gas_estimate": gas_estimate,
        "gas_limit": gas_limit,
        "gas_price_wei": gas_price_wei,
        "gas_cost_wei": gas_cost,
        "l1_headroom_wei": buffer_wei,
        "value_wei": value,
        "verdict": "PASS" if value > 0 else "BLOCK",
        "reason": ("sendable amount is positive after L2 gas and L1 "
                   "headroom" if value > 0 else
                   "balance does not cover L2 gas + L1 headroom — "
                   "nothing sendable"),
    }


# ------------------------------------------------------------ chain I/O

def _rpc_raw(url, method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1,
                          "method": method, "params": params})
    out = subprocess.run(["curl", "-s", "-m", "30", "-X", "POST", url,
                          "-H", "Content-Type: application/json",
                          "-d", payload],
                         capture_output=True, text=True).stdout
    try:
        return json.loads(out)
    except Exception:
        return {}


def rpc(method, params, rpcs=DEFAULT_RPCS):
    last = None
    for url in rpcs:
        r = _rpc_raw(url, method, params)
        if "result" in r:
            return r["result"]
        last = r.get("error")
    raise RuntimeError(f"{method}: {last}")


def eth_balance(addr, rpcs=DEFAULT_RPCS):
    return int(rpc("eth_getBalance", [addr, "latest"], rpcs), 16)


def nonce_of(addr, rpcs=DEFAULT_RPCS):
    return int(rpc("eth_getTransactionCount", [addr, "latest"], rpcs), 16)


def estimate_transfer_gas(frm, to, probe_value_wei, rpcs=DEFAULT_RPCS):
    """Estimate gas for a plain ETH transfer frm -> to.

    The probe value only needs to be plausible (half the balance in the
    original tooling); the estimate is what captures the destination's
    smart-wallet cost (~26k) vs a plain EOA (21k).
    """
    return int(rpc("eth_estimateGas",
                   [{"from": frm, "to": to, "value": hex(probe_value_wei)}],
                   rpcs), 16)


# ------------------------------------------------------------ execute

def execute_sweep(to, gas_price_wei, buffer_wei=DEFAULT_BUFFER_WEI,
                  safety_bps=DEFAULT_SAFETY_BPS, rpcs=DEFAULT_RPCS):
    """Execute one sweep. Key comes from SWEEP_SOURCE_KEY env only."""
    try:
        from eth_account import Account
        from eth_utils import keccak
    except ImportError:
        raise RuntimeError("execute mode requires eth-account and "
                           "eth-utils: pip install eth-account eth-utils")
    key = os.environ.get("SWEEP_SOURCE_KEY")
    if not key:
        raise RuntimeError("SWEEP_SOURCE_KEY env var is not set — "
                           "refusing to execute")
    acct = Account.from_key(key)
    frm = acct.address

    balance = eth_balance(frm, rpcs)
    estimate = estimate_transfer_gas(frm, to, max(balance // 2, 1), rpcs)
    plan = plan_sweep(balance, estimate, gas_price_wei, buffer_wei, safety_bps)
    if plan["verdict"] != "PASS":
        raise RuntimeError(f"plan BLOCKs: {plan['reason']}")

    nonce_before = nonce_of(frm, rpcs)
    dest_before = eth_balance(to, rpcs)
    tx = {"from": frm, "to": to, "value": plan["value_wei"], "data": b"",
          "gas": plan["gas_limit"], "gasPrice": gas_price_wei,
          "nonce": nonce_before, "chainId": CHAIN_ID}
    signed = Account.sign_transaction(tx, acct.key)
    # Verify before broadcast: the signature must recover to the source.
    assert Account.recover_transaction(
        signed.raw_transaction).lower() == frm.lower(), "signature mismatch"
    raw = "0x" + signed.raw_transaction.hex()
    txh = "0x" + keccak(signed.raw_transaction).hex()

    accepted = False
    last_err = None
    for url in rpcs:
        r = _rpc_raw(url, "eth_sendRawTransaction", [raw])
        if "result" in r:
            accepted = True
            break
        err = str(r.get("error", {}))
        if "already known" in err or "AlreadyImported" in err:
            accepted = True
            break
        last_err = err
    if not accepted:
        raise RuntimeError(f"send rejected everywhere: {last_err}")

    # A hash is not acceptance: poll for the receipt, then read back.
    for _ in range(45):
        time.sleep(4)
        for url in rpcs:
            r = _rpc_raw(url, "eth_getTransactionReceipt", [txh])
            if "result" in r and r["result"]:
                receipt = r["result"]
                if int(receipt["status"], 16) != 1:
                    raise RuntimeError(f"tx {txh} landed but REVERTED")
                dest_after = eth_balance(to, rpcs)
                nonce_after = nonce_of(frm, rpcs)
                if nonce_after != nonce_before + 1:
                    raise RuntimeError("nonce did not advance — "
                                       "read-back mismatch")
                if dest_after - dest_before != plan["value_wei"]:
                    raise RuntimeError("destination balance delta does "
                                       "not match the sent value")
                return {"tx": txh, "value_wei": plan["value_wei"],
                        "from": frm, "to": to, "verified": True}
    raise RuntimeError(f"tx {txh} unconfirmed after ~3 min — do NOT "
                       f"assume it landed; check before retrying")


# ------------------------------------------------------------ self-test

def self_test():
    gp = 50_000_000  # 0.05 gwei
    # Plain EOA destination: 21,000 estimate.
    p = plan_sweep(10 ** 16, 21_000, gp)
    assert p["gas_limit"] == 27_300 and p["verdict"] == "PASS", p
    assert p["value_wei"] == 10 ** 16 - 27_300 * gp - DEFAULT_BUFFER_WEI
    # Smart-wallet destination: ~26,248 estimate sizes larger, still PASS.
    p2 = plan_sweep(10 ** 16, 26_248, gp)
    assert p2["gas_limit"] == 34_122 and p2["verdict"] == "PASS", p2
    assert p2["value_wei"] < p["value_wei"]
    # The Dec-18 trap: sizing value = balance - gas exactly, with no L1
    # headroom, is what got rejected. With the buffer applied, a balance
    # that only just covers L2 gas BLOCKs instead of sending a doomed tx.
    exact = 27_300 * gp + DEFAULT_BUFFER_WEI
    p3 = plan_sweep(exact, 21_000, gp)
    assert p3["verdict"] == "BLOCK" and p3["value_wei"] == 0, p3
    p4 = plan_sweep(exact - 1, 21_000, gp)
    assert p4["verdict"] == "BLOCK" and p4["value_wei"] < 0, p4
    # Dust balance BLOCKs.
    assert plan_sweep(10 ** 12, 21_000, gp)["verdict"] == "BLOCK"
    print("self-test OK: sizing math pinned (EOA 21k, smart-wallet ~26k, "
          "exact-balance BLOCK, L1 headroom applied)")
    return 0


# ------------------------------------------------------------ main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="frm",
                    help="source address (plan mode; execute derives it "
                         "from SWEEP_SOURCE_KEY)")
    ap.add_argument("--to", help="destination address")
    ap.add_argument("--gas-price-gwei", type=float, default=0.05)
    ap.add_argument("--buffer-eth", type=float, default=0.00001,
                    help="L1-fee headroom to leave behind (default 0.00001)")
    ap.add_argument("--execute", action="store_true",
                    help="actually send (default is plan-only)")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()
    if not args.to:
        ap.error("--to is required")
    gas_price_wei = int(args.gas_price_gwei * 1e9)
    buffer_wei = int(args.buffer_eth * 1e18)

    if args.execute:
        result = execute_sweep(args.to, gas_price_wei, buffer_wei)
        print(f"CONFIRMED {result['tx']}: sent "
              f"{result['value_wei'] / 1e18:.6f} ETH "
              f"{result['from']} -> {result['to']} "
              f"(receipt status 1, nonce + balance read-back verified)")
        return 0

    if not args.frm:
        ap.error("--from is required in plan mode")
    balance = eth_balance(args.frm)
    estimate = estimate_transfer_gas(args.frm, args.to, max(balance // 2, 1))
    plan = plan_sweep(balance, estimate, gas_price_wei, buffer_wei)
    print(json.dumps(plan, indent=2))
    print(f"\nSendable: {plan['value_wei'] / 1e18:.6f} ETH of "
          f"{balance / 1e18:.6f} ETH (gas estimate {estimate}, limit "
          f"{plan['gas_limit']}, L1 headroom "
          f"{plan['l1_headroom_wei'] / 1e18:.6f} ETH).")
    print(f"PLAN ONLY — nothing signed or sent. Verdict: "
          f"{plan['verdict']} ({plan['reason']}). Estimates are "
          f"point-in-time: re-run the plan if you don't execute promptly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
