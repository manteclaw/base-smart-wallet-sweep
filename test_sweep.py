#!/usr/bin/env python3
"""Offline tests for sweep.py's sizing math.

Run: python3 -m unittest test_sweep -v   (or: python3 sweep.py --self-test)
No network, no keys — plan_sweep is a pure function.
"""
import unittest

from sweep import DEFAULT_BUFFER_WEI, plan_sweep

GP = 50_000_000  # 0.05 gwei, the gas price the original sweeps ran at


class TestSizing(unittest.TestCase):
    def test_plain_eoa_21k(self):
        p = plan_sweep(10 ** 16, 21_000, GP)
        self.assertEqual(p["gas_limit"], 27_300)  # 21,000 x 1.30
        self.assertEqual(p["verdict"], "PASS")
        self.assertEqual(p["value_wei"],
                         10 ** 16 - 27_300 * GP - DEFAULT_BUFFER_WEI)

    def test_smart_wallet_costs_more(self):
        # A smart-wallet destination estimated at 26,248 must size a
        # larger gas limit and a smaller sendable value than a plain EOA.
        eoa = plan_sweep(10 ** 16, 21_000, GP)
        smart = plan_sweep(10 ** 16, 26_248, GP)
        self.assertEqual(smart["gas_limit"], 34_122)
        self.assertLess(smart["value_wei"], eoa["value_wei"])
        self.assertEqual(smart["verdict"], "PASS")

    def test_exact_balance_blocks(self):
        # The OP-Stack trap: balance == L2 gas + headroom leaves zero
        # sendable — BLOCK, never a doomed send.
        exact = 27_300 * GP + DEFAULT_BUFFER_WEI
        p = plan_sweep(exact, 21_000, GP)
        self.assertEqual(p["verdict"], "BLOCK")
        self.assertEqual(p["value_wei"], 0)

    def test_below_exact_blocks_negative(self):
        exact = 27_300 * GP + DEFAULT_BUFFER_WEI
        p = plan_sweep(exact - 1, 21_000, GP)
        self.assertEqual(p["verdict"], "BLOCK")
        self.assertLess(p["value_wei"], 0)

    def test_dust_blocks(self):
        self.assertEqual(plan_sweep(10 ** 12, 21_000, GP)["verdict"], "BLOCK")

    def test_headroom_is_subtracted(self):
        p = plan_sweep(10 ** 16, 21_000, GP, buffer_wei=0)
        self.assertEqual(p["value_wei"], 10 ** 16 - 27_300 * GP)


if __name__ == "__main__":
    unittest.main()
