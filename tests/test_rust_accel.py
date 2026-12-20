"""Bit-exact parity and security tests for native Rust acceleration (atl_rust_core) vs pure Python."""

from __future__ import annotations

from decimal import Decimal
import time
import unittest

from agentic_trading_lab.multi_position import SCHEDULES
from agentic_trading_lab.rust_accel import (
    RUST_ACCEL_AVAILABLE,
    assess_charges,
    assess_charges_batch_totals,
    assess_charges_python,
    parse_xbrl_facts,
    parse_xbrl_facts_python,
)
from agentic_trading_lab.simulator import ValidationError


class RustAccelParityTests(unittest.TestCase):
    def test_exact_paise_and_half_up_stt_parity_across_boundary_turnovers(self) -> None:
        # Test exact half-up boundaries (.5 INR for STT, .005 INR for paise charges) across all schedules
        turnovers = [
            Decimal("0.01"),
            Decimal("500.00"),
            Decimal("499.99"),
            Decimal("5000.00"),
            Decimal("6000.00"),
            Decimal("9999.99"),
            Decimal("10000.00"),
            Decimal("14999.50"),
            Decimal("15000.00"),
            Decimal("25000.25"),
            Decimal("123456.78"),
            Decimal("454545.45"),
            Decimal("500000.00"),
            Decimal("999999.99"),
        ]
        for sched in SCHEDULES:
            for deb_dp in (False, True):
                for t in turnovers:
                    py_res = assess_charges_python(
                        t, sched.stt, sched.exchange, sched.sebi, sched.stamp,
                        sched.brokerage, sched.gst_percent, sched.dp_inr, deb_dp,
                    )
                    accel_res = assess_charges(
                        t, sched.stt, sched.exchange, sched.sebi, sched.stamp,
                        sched.brokerage, sched.gst_percent, sched.dp_inr, deb_dp,
                    )
                    self.assertEqual(accel_res, py_res)
                    self.assertEqual(tuple(map(str, accel_res)), tuple(map(str, py_res)))
        for s in (Decimal("0"), Decimal("0.01"), Decimal("500.00")):
            for sched in SCHEDULES:
                for deb_dp in (False, True):
                    py_s = tuple(str(x) for x in assess_charges_python(
                        s, sched.stt, sched.exchange, sched.sebi, sched.stamp,
                        sched.brokerage, sched.gst_percent, sched.dp_inr, deb_dp,
                    ))
                    rs_s = tuple(str(x) for x in assess_charges(
                        s, sched.stt, sched.exchange, sched.sebi, sched.stamp,
                        sched.brokerage, sched.gst_percent, sched.dp_inr, deb_dp,
                    ))
                    self.assertEqual(rs_s, py_s)

        batch = turnovers * 100
        flags = [i % 2 == 0 for i in range(len(batch))]
        s0 = SCHEDULES[0]
        batch_totals = assess_charges_batch_totals(
            batch, flags, s0.stt, s0.exchange, s0.sebi, s0.stamp, s0.brokerage, s0.gst_percent, s0.dp_inr
        )
        expected_totals = [
            sum(assess_charges_python(
                t, s0.stt, s0.exchange, s0.sebi, s0.stamp, s0.brokerage, s0.gst_percent, s0.dp_inr, flg
            )[:6]) + assess_charges_python(
                t, s0.stt, s0.exchange, s0.sebi, s0.stamp, s0.brokerage, s0.gst_percent, s0.dp_inr, flg
            )[7]
            for t, flg in zip(batch, flags, strict=True)
        ]
        self.assertEqual(batch_totals, expected_totals)

    def test_streaming_xbrl_parser_parity_and_xxe_rejection(self) -> None:
        sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
                    xmlns:in-bse-fin="http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin">
          <xbrli:context id="OneD"><xbrli:entity><xbrli:identifier>INFY</xbrli:identifier></xbrli:entity></xbrli:context>
          <in-bse-fin:RevenueFromOperations contextRef="Q2FY26" unitRef="INR_Crore">40986.00</in-bse-fin:RevenueFromOperations>
          <in-bse-fin:ProfitBeforeTax contextRef="Q2FY26" unitRef="INR_Crore">9120.50</in-bse-fin:ProfitBeforeTax>
          <in-bse-fin:NetProfit contextRef="Q2FY26" unitRef="INR_Crore">6506.00</in-bse-fin:NetProfit>
          <in-bse-fin:ReportingQuarter>Q2-FY26</in-bse-fin:ReportingQuarter>
        </xbrli:xbrl>
        """
        py_facts, py_sha = parse_xbrl_facts_python(sample_xml)
        rs_facts, rs_sha = parse_xbrl_facts(sample_xml)
        self.assertEqual(rs_facts, py_facts)
        self.assertEqual(rs_sha, py_sha)

        xxe = """<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><root>&lol;</root>"""
        with self.assertRaisesRegex(ValidationError, "forbidden"):
            parse_xbrl_facts(xxe)

        malformed = "<xbrli:xbrl><unclosed>123"
        with self.assertRaisesRegex(ValidationError, "Malformed"):
            parse_xbrl_facts(malformed)

    def test_benchmark_throughput_when_rust_is_compiled(self) -> None:
        s0 = SCHEDULES[0]
        batch = [Decimal("12345.67") + Decimal(i) for i in range(5000)]
        flags = [i % 3 == 0 for i in range(5000)]

        t0 = time.perf_counter()
        _ = [
            assess_charges_python(
                t, s0.stt, s0.exchange, s0.sebi, s0.stamp, s0.brokerage, s0.gst_percent, s0.dp_inr, flg
            )
            for t, flg in zip(batch, flags, strict=True)
        ]
        py_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        _ = assess_charges_batch_totals(
            batch, flags, s0.stt, s0.exchange, s0.sebi, s0.stamp, s0.brokerage, s0.gst_percent, s0.dp_inr
        )
        accel_ms = (time.perf_counter() - t1) * 1000
        if RUST_ACCEL_AVAILABLE:
            self.assertLess(accel_ms, py_ms)
